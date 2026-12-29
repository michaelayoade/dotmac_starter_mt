"""Every road that writes where somebody stands, the hourly job, and what the
history and a file say without the rights (D-1641, D-1685). Written new, not
run."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _change
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.models import Party, PartyPerson, PartyType
from dotmac_people import ending, falls, leave_steps, service, tasks, work
from dotmac_people.contracts import CreateEmployee, EmployeeStatus, Standing
from dotmac_people.manifest import module
from dotmac_people.models import Employee
from dotmac_people.records import Ending
from sqlalchemy.orm import Session

from tests.unit import test_people_leave as leave

#: Its database: every table of the staff, the settings and the audit stood in.
db = leave.db

#: A Wednesday.
WED = date(2030, 3, 6)


def _nothing(*args: object, **kwargs: object) -> None:
    return None


@pytest.fixture
def closing() -> SimpleNamespace:
    """The road that closes access; a test may make it fail."""
    return SimpleNamespace(run=_nothing, stuck=None)


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch, closing: SimpleNamespace) -> None:
    monkeypatch.setattr(work, "day_of", lambda _db, tenant: WED)
    monkeypatch.setattr(work, "_roads", lambda: (closing,))
    for name in ("start_list", "_hold", "_unhold", "_tell_decided"):
        monkeypatch.setattr(work, name, _nothing)
    monkeypatch.setattr(work, "person_picture_road", lambda: None)
    for module_ in (work, ending, tasks):
        monkeypatch.setattr(module_, "active_contributions", lambda point: ())
    monkeypatch.setattr(ending, "_bring_back_shifts", _nothing)
    monkeypatch.setattr(falls, "tell_planner", _nothing)
    monkeypatch.setattr(leave_steps, "tell_planner", _nothing)
    monkeypatch.setattr(service, "_hired", _nothing)
    monkeypatch.setattr(tasks, "company_day", lambda _db, tenant, at: at.date())
    monkeypatch.setattr(tasks.planning, "apply_due", _nothing)
    monkeypatch.setattr(tasks.planning, "propose_absences", _nothing)
    monkeypatch.setattr(tasks.grievance, "tell_unread", _nothing)
    monkeypatch.setattr(tasks, "_cancel_shifts", _nothing)


def _job(db: Session, tenant_id: Any, day: date, at: time) -> Any:
    started = datetime.combine(day, at, UTC)
    return tasks.close_due_job(
        db, TenantScope(tenant_id), SimpleNamespace(started_at=started)
    )


def _ordered(db: Session, days: int = 3) -> tuple[Employee, dict[str, Any]]:
    tenant = leave._tenant(db)
    employee, _ = leave._staff(db, tenant)
    who = {"tenant_id": tenant.id, "actor": uuid4(), "employee_id": employee.id}
    work.end_employment(
        db,
        **who,
        last_day=WED + timedelta(days=days),
        how=Ending.RESIGNED,
        reason="made up",
    )
    return employee, who


@pytest.mark.parametrize("fails", [False, True])
def test_the_job_says_has_left_only_after_the_last_day(
    db: Session,
    closing: SimpleNamespace,
    fails: bool,
) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("closing failed")

    if fails:
        closing.run = broken
    employee, who = _ordered(db)
    last = WED + timedelta(days=3)
    _job(db, who["tenant_id"], last, time(23, 30))
    assert employee.standing == Standing.WORKS_HERE
    done = _job(db, who["tenant_id"], last + timedelta(days=1), time(0, 30))
    db.refresh(employee)
    assert employee.standing == Standing.HAS_LEFT
    assert done.counters["failed"] == int(fails)


def test_the_job_says_who_is_back_from_leave(db: Session) -> None:
    tenant = leave._tenant(db)
    employee, row = leave._asked(db, tenant)
    leave._take(db, row, uuid4(), "approve")
    assert employee.standing == Standing.AWAY
    _job(db, tenant.id, WED + timedelta(days=1), time(0, 30))
    db.refresh(employee)
    assert employee.standing == Standing.WORKS_HERE


def test_cancelled_leave_says_works_here(db: Session) -> None:
    tenant = leave._tenant(db)
    employee, row = leave._asked(db, tenant)
    leave._take(db, row, uuid4(), "approve")
    leave._take(db, row, uuid4(), "cancel")
    assert employee.standing == Standing.WORKS_HERE


def test_suspending_and_lifting(db: Session) -> None:
    tenant = leave._tenant(db)
    employee, _ = leave._staff(db, tenant)
    row = work.suspend(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        employee_id=employee.id,
        from_day=WED,
        until_day=None,
        with_pay=True,
        explanation="made up",
    )
    assert employee.standing == Standing.AWAY
    work.lift_suspension(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        suspension_id=row.id,
        last_day=WED - timedelta(days=1),
        reason="made up",
    )
    assert employee.standing == Standing.WORKS_HERE


def test_ordering_moving_and_taking_back_an_ending(db: Session) -> None:
    employee, who = _ordered(db)
    assert employee.standing == Standing.WORKS_HERE
    ending.move(db, **who, last_day=WED - timedelta(days=1), why="made up")
    assert employee.standing == Standing.HAS_LEFT
    other, who = _ordered(db)
    other.standing = Standing.NOT_STARTED  # so that the write is seen
    ending.take_back(db, **who, why="stays")
    assert other.standing == Standing.WORKS_HERE


def test_hiring_and_taking_on_again(db: Session) -> None:
    PartyPerson.__table__.create(db.get_bind(), checkfirst=True)
    tenant = leave._tenant(db)
    party = Party(tenant_id=tenant.id, party_type=PartyType.person, display_name="Ada")
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Ada", last_name="Made Up"))
    db.flush()
    employee = service.create_employee(
        db,
        scope=TenantScope(tenant.id),
        command=CreateEmployee(
            party_id=party.id,
            employee_code="e-1",
            date_of_joining=date(2020, 1, 6),
        ),
    )
    assert employee.standing == Standing.WORKS_HERE
    employee.status = EmployeeStatus.RESIGNED
    employee.date_of_leaving = WED - timedelta(days=30)
    employee.standing = Standing.HAS_LEFT
    db.flush()
    service.take_on(db, employee, WED)
    assert employee.standing == Standing.WORKS_HERE


def test_the_history_says_only_that_the_status_changed() -> None:
    column = Employee.__table__.c.status
    said = _change(column, old="ACTIVE", new="SUSPENDED")
    assert said == {"field": "status", "private": True}


def _read(
    db: Session,
    tenant_id: Any,
    column: str,
    road: Use,
    *rights: str,
    **filters: str,
) -> Any:
    data = next(one for one in module.datasets if one.code == "people.employee")
    viewer = Viewer(person_id=uuid4(), holds=rights.__contains__, audience="staff")
    query = DatasetQuery(
        viewer=viewer,
        columns=(column,),
        filters=filters,
        after=None,
        limit=10,
        road=road,
    )
    return data.reader.page(db, TenantScope(tenant_id), query).rows


def test_a_file_and_a_list_without_the_rights(db: Session) -> None:
    tenant = leave._tenant(db)
    leave._staff(db, tenant)
    for road in (Use.FILE, Use.LIST):
        for column in ("status", "date_of_leaving", "returns_on"):
            with pytest.raises(QueryRefused):
                _read(db, tenant.id, column, road)
    # a saved filter or layout that names the status is refused, not widened
    with pytest.raises(QueryRefused):
        _read(db, tenant.id, "standing", Use.LIST, status="SUSPENDED")
    assert _read(db, tenant.id, "standing", Use.FILE)
    assert _read(db, tenant.id, "date_of_leaving", Use.LIST, "people.last_day.read")
