"""The word people read of where somebody stands (D-1641). Written new, not
run."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from dotmac_kernel.models import Base, Party, PartyType, Tenant
from dotmac_people.contracts import EmployeeStatus, Standing
from dotmac_people.manifest import module
from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, Suspension
from dotmac_people.staff_standing import follow_standing
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
TODAY = date(2026, 6, 10)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    tables = [m.__table__ for m in (Tenant, Party, Employee, LeaveRequest, Suspension)]
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _person(db: Session, status: EmployeeStatus, last: date | None = None) -> Employee:
    party = Party(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        party_type=PartyType.person,
        display_name="Ada",
    )
    db.add(party)
    db.flush()
    row = Employee(
        tenant_id=TENANT,
        party_id=party.id,
        employee_code=uuid.uuid4().hex[:8],
        date_of_joining=date(2026, 1, 1),
        date_of_leaving=last,
        status=EmployeeStatus.ACTIVE,
    )
    db.add(row)
    db.flush()
    if status != EmployeeStatus.ACTIVE:
        row.status = status
        db.flush()
    return row


def test_suspended_and_on_leave_read_the_same(db: Session) -> None:
    suspended = _person(db, EmployeeStatus.SUSPENDED)
    on_leave = _person(db, EmployeeStatus.ON_LEAVE)
    follow_standing(db, TENANT, TODAY)
    assert suspended.standing == on_leave.standing == Standing.AWAY


def test_notice_reads_works_here_until_the_last_day_is_over(db: Session) -> None:
    row = _person(db, EmployeeStatus.RESIGNED, TODAY)
    follow_standing(db, TENANT, TODAY - timedelta(days=3), row.id)
    assert row.standing == Standing.WORKS_HERE
    follow_standing(db, TENANT, TODAY, row.id)
    assert row.standing == Standing.WORKS_HERE
    follow_standing(db, TENANT, TODAY + timedelta(days=1))
    assert row.standing == Standing.HAS_LEFT


def test_suspended_and_then_ended_stays_away_until_the_day(db: Session) -> None:
    row = _person(db, EmployeeStatus.TERMINATED, TODAY)
    db.add(
        Suspension(
            tenant_id=TENANT,
            employee_id=row.id,
            from_day=TODAY - timedelta(days=5),
            until_day=TODAY,
            with_pay=True,
            explanation="Example",
        )
    )
    follow_standing(db, TENANT, TODAY, row.id)
    assert row.standing == Standing.AWAY


def test_who_has_not_started(db: Session) -> None:
    # D-1459: a new employee cannot start in DRAFT or move into it.
    ahead = _person(db, EmployeeStatus.ACTIVE)
    follow_standing(db, TENANT, date(2025, 12, 1))
    assert ahead.standing == Standing.NOT_STARTED


def test_the_staff_list_says_standing_and_keeps_the_rest_behind_rights() -> None:
    data = next(one for one in module.datasets if one.code == "people.employee")
    columns = {column.name: column for column in data.columns}
    assert "status" not in columns
    assert "status" not in {item.name for item in data.filters}
    assert columns["standing"].permission is None
    assert columns["employment_status"].permission == "people.suspension.read"
    for name in ("date_of_leaving", "returns_on"):
        assert columns[name].permission == "people.last_day.read"
