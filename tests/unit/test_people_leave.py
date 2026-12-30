"""Leave balances, who decides, and the end of an employment."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import work_calendar
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, CompanyDayOff, Party, PartyType, Tenant
from dotmac_kernel.record_actions import Act
from dotmac_kernel.settings_models import DomainSetting
from dotmac_people import employed, leave_steps, work
from dotmac_people.models import Employee
from dotmac_people.records import (
    AttendanceAsk,
    AttendanceCorrection,
    AttendanceDay,
    Cause,
    Ending,
    LeaveRequest,
    LeaveStatus,
    LeaveType,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

#: Who holds the right to decide for anyone, where a test says so.
_NOT_A_DECIDER: set = set()


def _today() -> date:
    """The day of a company that has set no time zone: world time."""
    return datetime.now(UTC).date()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.schema == "mod_people"
            or table.name
            in (
                "tenants",
                "parties",
                "company_calendars",
                "company_days_off",
                # access ending is told as an event
                "outbox_events",
            )
        ],
    )
    # Settings, the audit and the manager are not this test's subject.
    monkeypatch.setattr(work, "_record", lambda *args, **kwargs: None)
    monkeypatch.setattr(work, "manager_to_ask", lambda *args: None)
    monkeypatch.setattr(
        work, "resolve", lambda db, spec, **kwargs: spec.default, raising=True
    )
    monkeypatch.setattr(work_calendar, "company_zone", lambda *args: UTC)
    monkeypatch.setattr(
        leave_steps,
        "_holds",
        lambda db, tenant, actor, code: actor not in _NOT_A_DECIDER,
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def _take(
    db: Session, row: LeaveRequest, actor: UUID, code: str, reason: str = ""
) -> None:
    """One step as the road takes it: from its statuses, judged, then done."""
    action = next(a for a in LeaveRequest.__kind__.lifecycle.actions if a.code == code)
    locked = SimpleNamespace(actor_id=str(actor), tenant_id=row.tenant_id)
    step = leave_steps.STEPS[code]
    with _steps_by_action([LeaveRequest.__table__], ()):
        if row.status.value not in action.from_states:
            raise work.Refused("Not from this status.")
        if why := step.blocked(locked, row):
            raise work.Refused(why)
        step.rule(locked, row, Act(row.id, reason), datetime.now(UTC))
        db.flush()


def _asked(
    db: Session, tenant: Tenant, **more: object
) -> tuple[Employee, LeaveRequest]:
    employee, kind = _staff(db, tenant)
    kind.unpaid = True
    first = _today()
    while first.weekday() > 4:
        first += timedelta(days=1)
    row = work.ask_leave(
        db,
        tenant_id=tenant.id,
        actor=employee.party_id,
        employee_id=employee.id,
        leave_type_id=kind.id,
        first=first,
        last=first,
        **more,
    )
    return employee, row


def _staff(db: Session, tenant: Tenant) -> tuple[Employee, LeaveType]:
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Test Person"
    )
    db.add(party)
    db.flush()
    employee = Employee(
        tenant_id=tenant.id,
        party_id=party.id,
        employee_code=uuid4().hex[:8],
        date_of_joining=date(2020, 1, 6),
        status="ACTIVE",
    )
    kind = LeaveType(tenant_id=tenant.id, code=uuid4().hex[:8], name="Annual")
    db.add_all([employee, kind])
    db.flush()
    return employee, kind


def _tenant(db: Session) -> Tenant:
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    return tenant


def test_a_balance_follows_its_movements_and_a_second_person_is_a_setting(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    employee, kind = _staff(db, tenant)
    hr = uuid4()
    common = {"tenant_id": tenant.id, "employee_id": employee.id}
    work.move_days(
        db,
        **common,
        actor=hr,
        leave_type_id=kind.id,
        year=2030,
        days=Decimal(5),
        cause=Cause.GRANT,
    )
    row = work.ask_leave(
        db,
        **common,
        actor=employee.party_id,
        leave_type_id=kind.id,
        first=date(2030, 3, 4),
        last=date(2030, 3, 10),
    )
    assert row.days == 5  # the weekend is not counted
    with monkeypatch.context() as patched:
        patched.setattr(leave_steps, "second_person", lambda *args: True)
        with pytest.raises(work.Refused, match="Somebody else"):
            _take(db, row, employee.party_id, "approve")
    _take(db, row, hr, "approve")
    assert work.balance(db, tenant.id, employee.id, kind.id, 2030) == 0
    _take(db, row, hr, "cancel")
    assert row.status == LeaveStatus.CANCELLED
    assert work.balance(db, tenant.id, employee.id, kind.id, 2030) == 5


def test_an_employment_is_not_ended_while_nothing_closes_access(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    monkeypatch.setattr(work, "active_contributions", lambda point: ())
    with pytest.raises(work.Refused):
        work.end_employment(
            db,
            tenant_id=tenant.id,
            actor=uuid4(),
            employee_id=employee.id,
            last_day=_today() - timedelta(days=1),
            how=Ending.RESIGNED,
            reason="made up",
        )
    assert employee.status == "ACTIVE"


def test_on_leave_says_what_approved_leave_says(db: Session) -> None:
    tenant = _tenant(db)
    employee, kind = _staff(db, tenant)
    kind.unpaid = True  # no balance needed
    first = _today()
    while first.weekday() > 4:
        first += timedelta(days=1)
    row = work.ask_leave(
        db,
        tenant_id=tenant.id,
        actor=employee.party_id,
        employee_id=employee.id,
        leave_type_id=kind.id,
        first=first,
        last=first,
    )
    assert employee.status == "ACTIVE"
    _take(db, row, uuid4(), "approve")
    work.follow_leave(db, employee, first)
    assert employee.status == "ON_LEAVE"
    work.follow_leave(db, employee, first + timedelta(days=1))
    assert employee.status == "ACTIVE"


def test_leave_to_come_late_writes_no_day(db: Session) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    work.ask_correction(
        db,
        tenant_id=tenant.id,
        actor=employee.party_id,
        first=_today(),
        last=_today(),
        explanation="made up",
        ask=AttendanceAsk.COME_LATE,
    )
    row = db.scalars(select(AttendanceCorrection)).one()
    work.decide_correction(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        correction_id=row.id,
        approve=True,
        any_of=True,
        manager=False,
    )
    assert db.scalars(select(AttendanceDay)).all() == []


@pytest.mark.parametrize("asked", [False, True])
def test_a_position_is_kept_only_where_the_company_asks(
    db: Session, monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    monkeypatch.setattr(work, "asks_location", lambda *args: asked)
    work.check(
        db,
        tenant_id=tenant.id,
        actor=employee.party_id,
        leaving=False,
        position=("1.5", "2.5"),
    )
    row = db.scalars(select(AttendanceDay)).one()
    assert (row.came_latitude is not None) is asked


def test_a_suspension_stands_down_and_lifting_brings_back(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    away: list[str] = []
    road = SimpleNamespace(
        away=lambda db, t, person, first, last, source: away.append(source),
        back=lambda db, t, source: away.clear(),
    )
    monkeypatch.setattr(
        work,
        "active_contributions",
        lambda point: (road,) if point == work.LEAVE_ROADS else (),
    )
    words = {
        "tenant_id": tenant.id,
        "employee_id": employee.id,
        "from_day": _today(),
        "until_day": None,
        "with_pay": True,
        "explanation": "made up",
    }
    with pytest.raises(work.Refused):
        work.suspend(db, actor=employee.party_id, **words)
    row = work.suspend(db, actor=uuid4(), **words)
    assert employee.status == "SUSPENDED"
    assert away == [f"suspension:{employee.id}"]
    work.lift_suspension(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        suspension_id=row.id,
        last_day=_today() - timedelta(days=1),
        reason="made up",
    )
    assert employee.status == "ACTIVE"
    assert away == []
    assert row.never_held and row.lifted_on == _today() and row.lifted_reason
    assert db.get(type(row), row.id) is row


def test_leave_counts_by_the_company_calendar(db: Session) -> None:
    tenant = _tenant(db)
    db.add(CompanyDayOff(tenant_id=tenant.id, day=date(2026, 3, 4), name="Day off"))
    db.flush()
    monday, friday = date(2026, 3, 2), date(2026, 3, 6)

    assert len(work.working_days(db, tenant.id, monday, friday)) == 4
    assert len(work.working_days(db, tenant.id, monday, friday, holidays=False)) == 5


def test_a_years_days_are_given_once(db: Session) -> None:
    tenant = _tenant(db)
    employee, kind = _staff(db, tenant)
    kind.days_a_year = 20
    db.flush()
    asked = {
        "tenant_id": tenant.id,
        "employee_id": employee.id,
        "actor": uuid4(),
        "leave_type_id": kind.id,
        "year": 2030,
        "cause": Cause.GRANT,
    }
    work.move_days(db, **asked, days=None)
    with pytest.raises(work.Refused, match="already given"):
        work.move_days(db, **asked, days=None)
    # a number typed still adds
    work.move_days(db, **asked, days=Decimal(2))


def test_own_leave_is_cancelled_until_it_has_begun(db: Session) -> None:
    tenant = _tenant(db)
    employee, row = _asked(db, tenant)
    _take(db, row, employee.party_id, "cancel")
    assert row.status == LeaveStatus.CANCELLED


def test_leave_that_has_begun_is_cancelled_by_somebody_else(db: Session) -> None:
    tenant = _tenant(db)
    employee, row = _asked(db, tenant)
    _take(db, row, uuid4(), "approve")
    row.from_day = _today()
    with pytest.raises(work.Refused, match="has begun"):
        _take(db, row, employee.party_id, "cancel")
    _take(db, row, uuid4(), "cancel")


def test_only_the_manager_asked_or_a_decider_decides(db: Session) -> None:
    tenant = _tenant(db)
    _, row = _asked(db, tenant)
    manager, stranger = uuid4(), uuid4()
    row.asked_party_id = manager
    _NOT_A_DECIDER.update({manager, stranger})
    with pytest.raises(work.Refused, match="not yours"):
        _take(db, row, stranger, "approve")
    with pytest.raises(work.Refused, match="not yours"):
        _take(db, row, stranger, "cancel")
    _take(db, row, manager, "approve")


def test_a_refusal_says_why_and_takes_no_days(db: Session) -> None:
    tenant = _tenant(db)
    _, row = _asked(db, tenant)
    with pytest.raises(ConflictError, match="why"):
        _take(db, row, uuid4(), "refuse", "  ")
    _take(db, row, uuid4(), "refuse", "Cover is short that week")
    assert row.status == LeaveStatus.REFUSED
    assert row.refusal == "Cover is short that week"


def test_without_the_right_to_decide_only_what_is_asked_of_me_is_seen() -> None:
    me = uuid4()
    said = str(leave_steps.asked_of_me(SimpleNamespace(person_id=me)))
    assert "asked_party_id" in said


def test_employed_is_a_running_employment_with_or_without_a_sign_in(
    db: Session,
) -> None:
    tenant = _tenant(db)
    person, _ = _staff(db, tenant)
    assert person.party_id in db.scalars(employed.employed(db, tenant.id)).all()

    person.date_of_leaving = _today() - timedelta(days=1)
    db.flush()

    assert person.party_id not in db.scalars(employed.employed(db, tenant.id)).all()
