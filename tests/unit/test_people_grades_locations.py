"""Service and model rules for dotmac-people grades and work locations (a3).

SQLite, no RLS: these tests prove the service's own decisions and the
dialect-neutral model checks.  Tenant isolation, the composite foreign keys and
the PostgreSQL-only checks are proven on PostgreSQL in
``tests/test_people_isolation.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from datetime import date

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_people.contracts import (
    CircleBoundary,
    Conflict,
    CreateEmployee,
    CreateGrade,
    CreateLocation,
    InvalidLifecycle,
    LocationKind,
    NotFound,
    PolygonBoundary,
    ReviseGrade,
    ReviseLocation,
)
from dotmac_people.models import TENANT_TABLES, Employee, Grade, Location
from dotmac_people.service import (
    create_employee,
    create_grade,
    create_location,
    get_grade,
    get_location,
    list_grades,
    list_locations,
    revise_grade,
    revise_location,
    set_employee_grade,
    set_employee_location,
    set_grade_active,
    set_location_active,
)
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
SCOPE_A = TenantScope(TENANT_A)
SCOPE_B = TenantScope(TENANT_B)
TRIANGLE = PolygonBoundary(points=((6.5, 3.3), (6.6, 3.3), (6.6, 3.4)))


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    Tenant.__table__.create(engine)
    Party.__table__.create(engine)
    PartyPerson.__table__.create(engine)
    from dotmac_people import models

    for table_name in TENANT_TABLES:
        models.metadata_table(table_name).create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="alpha", name="Alpha"),
                Tenant(id=TENANT_B, slug="bravo", name="Bravo"),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


def _person(db: Session, tenant: uuid.UUID, name: str) -> uuid.UUID:
    party_id = uuid.uuid4()
    db.add(
        Party(
            id=party_id,
            tenant_id=tenant,
            party_type=PartyType.person,
            display_name=name,
        )
    )
    db.flush()
    db.add(PartyPerson(party_id=party_id, first_name=name, last_name="Person"))
    db.flush()
    return party_id


def _employee(db: Session, **extra: object) -> Employee:
    return create_employee(
        db,
        scope=SCOPE_A,
        command=CreateEmployee(
            party_id=_person(db, TENANT_A, "Ada"),
            employee_code=f"e-{uuid.uuid4().hex[:6]}",
            date_of_joining=date(2026, 1, 1),
            **extra,  # type: ignore[arg-type]
        ),
    )


# --- grades ------------------------------------------------------------------


def test_grade_is_normalized_and_returned_as_an_immutable_record(db: Session) -> None:
    record = create_grade(
        db, scope=SCOPE_A, command=CreateGrade(code=" g1 ", name=" Senior ", rank=3)
    )
    assert (record.code, record.name, record.rank, record.is_active) == (
        "G1",
        "Senior",
        3,
        True,
    )
    assert record.tenant_id == TENANT_A
    with pytest.raises(FrozenInstanceError):
        record.rank = 9  # type: ignore[misc]
    assert get_grade(db, scope=SCOPE_A, grade_id=record.id) == record


@pytest.mark.parametrize(
    "command",
    (
        CreateGrade(code="  ", name="x"),
        CreateGrade(code="x", name=" "),
        CreateGrade(code="x" * 21, name="x"),
        CreateGrade(code="x", name="n" * 101),
        CreateGrade(code="x", name="n", rank=2**31),
    ),
)
def test_grade_text_and_rank_limits_are_refused(
    db: Session, command: CreateGrade
) -> None:
    with pytest.raises(ValueError):
        create_grade(db, scope=SCOPE_A, command=command)


def test_grade_rank_must_be_a_real_integer(db: Session) -> None:
    with pytest.raises(TypeError):
        create_grade(
            db, scope=SCOPE_A, command=CreateGrade(code="x", name="n", rank=True)
        )


def test_grade_code_is_unique_per_tenant_and_free_in_another(db: Session) -> None:
    create_grade(db, scope=SCOPE_A, command=CreateGrade(code="g1", name="One"))
    with pytest.raises(Conflict):
        create_grade(db, scope=SCOPE_A, command=CreateGrade(code="G1", name="Again"))
    other = create_grade(db, scope=SCOPE_B, command=CreateGrade(code="g1", name="One"))
    assert other.tenant_id == TENANT_B


def test_grade_revision_keeps_code_unique_and_active_state(db: Session) -> None:
    first = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="g1", name="One"))
    second = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="g2", name="Two"))
    set_grade_active(db, scope=SCOPE_A, grade_id=first.id, active=False)
    with pytest.raises(Conflict):
        revise_grade(
            db,
            scope=SCOPE_A,
            command=ReviseGrade(
                grade_id=second.id, code="g1", name="Two", description=None, rank=0
            ),
        )
    revised = revise_grade(
        db,
        scope=SCOPE_A,
        command=ReviseGrade(
            grade_id=first.id, code="g1", name="Uno", description="d", rank=7
        ),
    )
    assert (revised.name, revised.description, revised.rank) == ("Uno", "d", 7)
    assert revised.is_active is False


def test_grades_are_listed_by_rank_inside_the_tenant_only(db: Session) -> None:
    low = create_grade(
        db, scope=SCOPE_A, command=CreateGrade(code="a", name="Low", rank=1)
    )
    high = create_grade(
        db, scope=SCOPE_A, command=CreateGrade(code="b", name="High", rank=9)
    )
    create_grade(db, scope=SCOPE_B, command=CreateGrade(code="c", name="Elsewhere"))
    set_grade_active(db, scope=SCOPE_A, grade_id=low.id, active=False)
    assert [g.id for g in list_grades(db, scope=SCOPE_A)] == [high.id, low.id]
    assert [g.id for g in list_grades(db, scope=SCOPE_A, active=True)] == [high.id]
    with pytest.raises(NotFound):
        get_grade(db, scope=SCOPE_B, grade_id=high.id)
    with pytest.raises(ValueError):
        list_grades(db, scope=SCOPE_A, limit=0)


def test_grade_has_no_money_field() -> None:
    names = set(Grade.__table__.c.keys())
    assert {"code", "name", "rank", "description", "is_active"} <= names
    assert not [n for n in names if any(w in n for w in ("salary", "min_", "max_"))]


# --- locations ---------------------------------------------------------------


def test_circle_location_round_trips_as_typed_data(db: Session) -> None:
    record = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="hq",
            name="Head office",
            kind=LocationKind.HEAD_OFFICE,
            address_line_1=" 1 Example Road ",
            city="Lagos",
            country_code="NG",
            latitude=6.5244,
            longitude=3.3792,
            boundary=CircleBoundary(radius_m=150),
            boundary_enabled=True,
        ),
    )
    assert record.code == "HQ"
    assert record.address_line_1 == "1 Example Road"
    assert record.boundary == CircleBoundary(radius_m=150)
    assert record.boundary_enabled is True
    assert record.details_withheld is False
    assert get_location(db, scope=SCOPE_A, location_id=record.id) == record


def test_polygon_points_keep_positionings_latitude_first_order(db: Session) -> None:
    record = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(code="plant", name="Plant", boundary=TRIANGLE),
    )
    assert record.boundary == TRIANGLE
    row = db.scalar(select(Location).where(Location.id == record.id))
    assert row is not None
    assert row.boundary_points == [[6.5, 3.3], [6.6, 3.3], [6.6, 3.4]]
    assert (row.boundary_kind, row.boundary_radius_m) == ("polygon", None)


@pytest.mark.parametrize(
    "fields",
    (
        {"boundary": CircleBoundary(radius_m=100)},  # circle needs a position
        {"latitude": 1.0, "longitude": 1.0, "boundary": CircleBoundary(radius_m=0)},
        {"latitude": 1.0, "longitude": 1.0, "boundary": CircleBoundary(radius_m=-5)},
        {"latitude": 1.0, "longitude": 1.0, "boundary": CircleBoundary(radius_m=True)},
        {"boundary": PolygonBoundary(points=((1.0, 1.0), (2.0, 2.0)))},
        {"boundary": PolygonBoundary(points=((1.0, 1.0), (2.0, 2.0), (91.0, 0.0)))},
        {"boundary": PolygonBoundary(points=((1.0, 1.0), (2.0, 2.0), (0.0, 181.0)))},
        {
            "boundary": PolygonBoundary(
                points=((1.0, 1.0), (2.0, 2.0), (float("nan"), 0.0))
            )
        },
        {"boundary_enabled": True},  # enabled with no shape
        {"latitude": 1.0},  # position needs both numbers
        {"latitude": 91.0, "longitude": 0.0},
        {"latitude": 0.0, "longitude": -181.0},
        {"latitude": float("inf"), "longitude": 0.0},
        {"country_code": "ng"},
        {"country_code": "NGA"},
        {"country_code": "N1"},
    ),
)
def test_bad_location_data_is_refused_by_the_service(
    db: Session, fields: dict[str, object]
) -> None:
    with pytest.raises(ValueError):
        create_location(
            db,
            scope=SCOPE_A,
            command=CreateLocation(code="x", name="X", **fields),  # type: ignore[arg-type]
        )


def test_location_code_and_name_are_trimmed_not_empty_and_bounded(db: Session) -> None:
    for code, name in (("", "n"), ("c", "  "), ("c" * 21, "n"), ("c", "n" * 101)):
        with pytest.raises(ValueError):
            create_location(
                db, scope=SCOPE_A, command=CreateLocation(code=code, name=name)
            )


def test_blank_optional_text_is_stored_as_empty_not_as_spaces(db: Session) -> None:
    record = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="x", name="X", city="   ", country_code=" ", postal_code=""
        ),
    )
    assert (record.city, record.country_code, record.postal_code) == (None, None, None)


def _revise(location_id: uuid.UUID, **fields: object) -> ReviseLocation:
    """Every ReviseLocation field is required; unset ones are passed as empty."""
    values: dict[str, object] = {
        "kind": None,
        "address_line_1": None,
        "address_line_2": None,
        "city": None,
        "region": None,
        "postal_code": None,
        "country_code": None,
        "latitude": None,
        "longitude": None,
        "boundary": None,
        "boundary_enabled": False,
        **fields,
    }
    return ReviseLocation(location_id=location_id, **values)  # type: ignore[arg-type]


def test_revise_location_requires_every_field() -> None:
    """A field left out is an error, never a silent erasure."""
    with pytest.raises(TypeError):
        ReviseLocation(location_id=uuid.uuid4(), code="a", name="A")  # type: ignore[call-arg]


def test_location_revision_replaces_fields_and_keeps_code_unique(db: Session) -> None:
    a = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="a",
            name="A",
            latitude=1.0,
            longitude=2.0,
            boundary=CircleBoundary(radius_m=10),
            boundary_enabled=True,
        ),
    )
    b = create_location(db, scope=SCOPE_A, command=CreateLocation(code="b", name="B"))
    with pytest.raises(Conflict):
        revise_location(
            db,
            scope=SCOPE_A,
            command=_revise(b.id, code="a", name="B"),
        )
    revised = revise_location(
        db,
        scope=SCOPE_A,
        command=_revise(a.id, code="a", name="A2", boundary=TRIANGLE),
    )
    assert revised.boundary == TRIANGLE
    assert revised.boundary_enabled is False
    assert (revised.latitude, revised.longitude) == (None, None)
    row = db.scalar(select(Location).where(Location.id == a.id))
    assert row is not None and row.boundary_radius_m is None


def test_list_withholds_remote_and_kindless_details_but_flags_them(db: Session) -> None:
    home = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="home",
            name="Home office",
            kind=LocationKind.REMOTE,
            address_line_1="2 Private Close",
            latitude=6.1,
            longitude=3.1,
            boundary=CircleBoundary(radius_m=30),
            boundary_enabled=True,
        ),
    )
    kindless = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="nokind", name="No kind", city="Abuja", latitude=9.0, longitude=7.0
        ),
    )
    empty_remote = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="anywhere", name="Anywhere", kind=LocationKind.REMOTE
        ),
    )
    office = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="office",
            name="Office",
            kind=LocationKind.BRANCH,
            address_line_1="3 Public Street",
            latitude=6.2,
            longitude=3.2,
        ),
    )
    listed = {r.id: r for r in list_locations(db, scope=SCOPE_A)}
    for hidden in (home, kindless):
        item = listed[hidden.id]
        assert item.details_withheld is True
        assert (item.address_line_1, item.city, item.latitude, item.longitude) == (
            None,
            None,
            None,
            None,
        )
        assert item.boundary is None and item.boundary_enabled is False
    assert listed[empty_remote.id].details_withheld is False
    assert listed[office.id].address_line_1 == "3 Public Street"
    assert listed[office.id].latitude == pytest.approx(6.2)
    # The single read returns everything; the caller owns the permission check.
    full = get_location(db, scope=SCOPE_A, location_id=home.id)
    assert full.address_line_1 == "2 Private Close"
    assert full.boundary == CircleBoundary(radius_m=30)
    assert full.details_withheld is False


def test_locations_are_tenant_scoped_and_can_be_deactivated(db: Session) -> None:
    mine = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="m", name="M")
    )
    create_location(db, scope=SCOPE_B, command=CreateLocation(code="m", name="M"))
    assert [r.id for r in list_locations(db, scope=SCOPE_A)] == [mine.id]
    with pytest.raises(NotFound):
        get_location(db, scope=SCOPE_B, location_id=mine.id)
    off = set_location_active(db, scope=SCOPE_A, location_id=mine.id, active=False)
    assert off.is_active is False
    assert list_locations(db, scope=SCOPE_A, active=True) == ()


def test_set_location_active_does_not_return_a_private_address(db: Session) -> None:
    home = create_location(
        db,
        scope=SCOPE_A,
        command=CreateLocation(
            code="home",
            name="Home",
            kind=LocationKind.REMOTE,
            address_line_1="2 Private Close",
            latitude=6.1,
            longitude=3.1,
        ),
    )
    result = set_location_active(db, scope=SCOPE_A, location_id=home.id, active=False)
    assert result.details_withheld is True
    assert (result.address_line_1, result.latitude, result.longitude) == (
        None,
        None,
        None,
    )
    assert result.is_active is False
    # The row itself is untouched, and the full read still has the address.
    full = get_location(db, scope=SCOPE_A, location_id=home.id)
    assert full.address_line_1 == "2 Private Close"


def test_none_boundary_points_are_sql_null_not_json_null(db: Session) -> None:
    """Without ``none_as_null`` the checks that read "no points" misjudge the row."""
    create_location(db, scope=SCOPE_A, command=CreateLocation(code="p", name="P"))
    stored = db.scalar(select(Location.id).where(Location.boundary_points.is_(None)))
    assert stored is not None


def _raw_location(**fields: object) -> Location:
    return Location(
        id=uuid.uuid4(),
        tenant_id=TENANT_A,
        code=f"r{uuid.uuid4().hex[:6]}",
        **{"name": "Raw", **fields},
    )


@pytest.mark.parametrize(
    "fields",
    (
        {"boundary_kind": "circle", "boundary_radius_m": 10},  # no position
        {"boundary_kind": "circle", "latitude": 1.0, "longitude": 1.0},  # no radius
        {
            "boundary_kind": "circle",
            "latitude": 1.0,
            "longitude": 1.0,
            "boundary_radius_m": 10,
            "boundary_points": [[1, 1], [2, 2], [3, 3]],
        },
        {"boundary_kind": "polygon"},  # no points
        {
            "boundary_kind": "polygon",
            "boundary_radius_m": 5,
            "boundary_points": [[1, 1]],
        },
        {"boundary_radius_m": 5},  # radius with no shape
        {"boundary_enabled": True},  # enabled with no kind
        {"boundary_kind": "square"},
        {"kind": "VILLA"},
        {"latitude": 5.0},
        {"latitude": 95.0, "longitude": 0.0},
        {"name": " padded"},
    ),
)
def test_model_checks_refuse_a_bad_row_even_without_the_service(
    db: Session, fields: dict[str, object]
) -> None:
    db.add(_raw_location(**fields))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


# --- employee references -----------------------------------------------------


def test_existing_employee_creation_is_unchanged_and_starts_with_no_references(
    db: Session,
) -> None:
    employee = _employee(db)
    assert employee.grade_id is None and employee.location_id is None


def test_new_employee_may_carry_an_active_grade_and_location(db: Session) -> None:
    grade = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="g", name="G"))
    place = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="l", name="L")
    )
    employee = _employee(db, grade_id=grade.id, location_id=place.id)
    assert (employee.grade_id, employee.location_id) == (grade.id, place.id)


def test_new_employee_refuses_inactive_missing_or_foreign_references(
    db: Session,
) -> None:
    grade = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="g", name="G"))
    place = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="l", name="L")
    )
    foreign_grade = create_grade(
        db, scope=SCOPE_B, command=CreateGrade(code="g", name="G")
    )
    foreign_place = create_location(
        db, scope=SCOPE_B, command=CreateLocation(code="l", name="L")
    )
    set_grade_active(db, scope=SCOPE_A, grade_id=grade.id, active=False)
    set_location_active(db, scope=SCOPE_A, location_id=place.id, active=False)
    for extra, error in (
        ({"grade_id": grade.id}, InvalidLifecycle),
        ({"location_id": place.id}, InvalidLifecycle),
        ({"grade_id": foreign_grade.id}, NotFound),
        ({"location_id": foreign_place.id}, NotFound),
        ({"grade_id": uuid.uuid4()}, NotFound),
    ):
        with pytest.raises(error):
            _employee(db, **extra)


def test_set_employee_grade_reports_old_and_new_and_allows_clearing(
    db: Session,
) -> None:
    first = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="a", name="A"))
    second = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="b", name="B"))
    employee = _employee(db)
    change = set_employee_grade(
        db, scope=SCOPE_A, employee_id=employee.id, grade_id=first.id
    )
    assert (change.employee_id, change.previous_id, change.new_id) == (
        employee.id,
        None,
        first.id,
    )
    change = set_employee_grade(
        db, scope=SCOPE_A, employee_id=employee.id, grade_id=second.id
    )
    assert (change.previous_id, change.new_id) == (first.id, second.id)
    assert employee.grade_id == second.id
    change = set_employee_grade(
        db, scope=SCOPE_A, employee_id=employee.id, grade_id=None
    )
    assert (change.previous_id, change.new_id) == (second.id, None)
    assert employee.grade_id is None


def test_set_employee_location_mirrors_the_grade_rules(db: Session) -> None:
    here = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="h", name="H")
    )
    employee = _employee(db)
    change = set_employee_location(
        db, scope=SCOPE_A, employee_id=employee.id, location_id=here.id
    )
    assert (change.previous_id, change.new_id) == (None, here.id)
    assert employee.location_id == here.id
    cleared = set_employee_location(
        db, scope=SCOPE_A, employee_id=employee.id, location_id=None
    )
    assert (cleared.previous_id, cleared.new_id) == (here.id, None)


def test_a_new_choice_must_be_active_but_an_existing_one_may_stay(db: Session) -> None:
    kept = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="k", name="K"))
    other = create_grade(db, scope=SCOPE_A, command=CreateGrade(code="o", name="O"))
    kept_place = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="k", name="K")
    )
    other_place = create_location(
        db, scope=SCOPE_A, command=CreateLocation(code="o", name="O")
    )
    employee = _employee(db, grade_id=kept.id, location_id=kept_place.id)
    set_grade_active(db, scope=SCOPE_A, grade_id=kept.id, active=False)
    set_grade_active(db, scope=SCOPE_A, grade_id=other.id, active=False)
    set_location_active(db, scope=SCOPE_A, location_id=kept_place.id, active=False)
    set_location_active(db, scope=SCOPE_A, location_id=other_place.id, active=False)
    # Deactivating leaves the employee where they were.
    assert (employee.grade_id, employee.location_id) == (kept.id, kept_place.id)
    # Re-saving the same inactive value is a no-op, not a refusal.
    unchanged = set_employee_grade(
        db, scope=SCOPE_A, employee_id=employee.id, grade_id=kept.id
    )
    assert unchanged.previous_id == unchanged.new_id == kept.id
    with pytest.raises(InvalidLifecycle):
        set_employee_grade(
            db, scope=SCOPE_A, employee_id=employee.id, grade_id=other.id
        )
    with pytest.raises(InvalidLifecycle):
        set_employee_location(
            db, scope=SCOPE_A, employee_id=employee.id, location_id=other_place.id
        )
    assert (employee.grade_id, employee.location_id) == (kept.id, kept_place.id)


def test_set_employee_reference_refuses_foreign_unknown_and_missing_rows(
    db: Session,
) -> None:
    employee = _employee(db)
    foreign = create_grade(db, scope=SCOPE_B, command=CreateGrade(code="f", name="F"))
    foreign_place = create_location(
        db, scope=SCOPE_B, command=CreateLocation(code="f", name="F")
    )
    with pytest.raises(NotFound):
        set_employee_grade(
            db, scope=SCOPE_A, employee_id=employee.id, grade_id=foreign.id
        )
    with pytest.raises(NotFound):
        set_employee_location(
            db, scope=SCOPE_A, employee_id=employee.id, location_id=foreign_place.id
        )
    with pytest.raises(NotFound):
        set_employee_grade(db, scope=SCOPE_B, employee_id=employee.id, grade_id=None)
    assert employee.grade_id is None and employee.location_id is None


def test_services_require_an_explicit_tenant_scope(db: Session) -> None:
    with pytest.raises(TypeError):
        list_grades(db, scope=TENANT_A)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        list_locations(db, scope=TENANT_A)  # type: ignore[arg-type]
