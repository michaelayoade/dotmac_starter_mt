"""Somebody under notice is employed until the last working day is over
(D-1725). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_people import (
    events,
    grievance,
    handbook,
    job_roles,
    manifest,
    planning,
    recruitment,
    reporting_line,
    staff_dates,
    still_here,
    work,
    workforce_leave,
)
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import (
    CompanyEvent,
    EmploymentPeriod,
    Ending,
    GrievancePerson,
    OpeningRecruiter,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_people_leave as leave

db = leave.db
#: A Wednesday, and the last working day of who has given notice.
WED, LAST = date(2030, 3, 6), date(2030, 3, 20)
NOW = datetime(2030, 3, 6, 9, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work, "day_of", lambda _db, tenant: WED)


def _leaving(db: Session, last: date = LAST) -> Employee:
    tenant = leave._tenant(db)
    employee, _ = leave._staff(db, tenant)
    employee.status = EmployeeStatus.RESIGNED
    employee.date_of_leaving = last
    employee.employee_name = "Ada"
    db.flush()
    return employee


def _found(db: Session, day: date) -> list[Employee]:
    return list(db.scalars(select(Employee).where(still_here.still_employed(day))))


def test_employed_through_the_last_day_and_closed_at_once(db: Session) -> None:
    employee = _leaving(db)
    assert _found(db, LAST) == [employee]
    assert _found(db, LAST + timedelta(days=1)) == []
    assert not still_here.is_gone(db, employee)
    _closed(db, employee)
    assert still_here.is_gone(db, employee)


def _closed(db: Session, employee: Employee) -> None:
    db.add(
        EmploymentPeriod(
            tenant_id=employee.tenant_id,
            employee_id=employee.id,
            started_on=employee.date_of_joining,
            ended_on=LAST,
            how=Ending.RESIGNED,
            reason="made up",
            ordered_by=uuid4(),
            closed_at=NOW,
        )
    )
    db.flush()


def test_an_absence_is_proposed_of_who_serves_notice(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    monkeypatch.setattr(planning, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(work, "working_days", lambda _db, _t, first, last: [first])
    assert planning.propose_absences(db, tenant_id=employee.tenant_id, on=WED) == 1
    assert planning.propose_absences(db, tenant_id=employee.tenant_id, on=LAST) == 1
    after = LAST + timedelta(days=2)
    assert planning.propose_absences(db, tenant_id=employee.tenant_id, on=after) == 0


def test_the_last_day_is_proposed_after_its_access_was_closed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    _closed(db, employee)
    monkeypatch.setattr(planning, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(work, "working_days", lambda _db, _t, first, last: [first])
    on = LAST + timedelta(days=1)
    assert planning.propose_absences(db, tenant_id=employee.tenant_id, on=on) == 1


def test_the_reporting_line_holds_the_last_day_and_no_ending_without_one(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    ids = [employee.id]
    monkeypatch.setattr(reporting_line, "day_of", lambda _db, tenant: LAST)
    assert reporting_line._names(db, employee.tenant_id, ids) == {employee.id: "Ada"}
    after = LAST + timedelta(days=1)
    monkeypatch.setattr(reporting_line, "day_of", lambda _db, tenant: after)
    assert reporting_line._names(db, employee.tenant_id, ids) == {}
    employee.date_of_leaving = None
    db.flush()
    assert reporting_line._names(db, employee.tenant_id, ids) == {}


def test_the_handbook_is_still_to_be_read_during_notice(db: Session) -> None:
    employee = _leaving(db)
    assert list(handbook._staff(db, employee.tenant_id, NOW)) == [employee]
    later = NOW + timedelta(days=30)
    assert list(handbook._staff(db, employee.tenant_id, later)) == []


def test_invited_to_an_event_up_to_the_last_day_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    monkeypatch.setattr(events, "_tell", lambda *a: None)
    for on_day, invited in ((LAST, 1), (LAST + timedelta(days=1), 0)):
        event = CompanyEvent(
            tenant_id=employee.tenant_id,
            title="Made up",
            on_day=on_day,
            status="planned",
        )
        db.add(event)
        db.flush()
        ctx: Any = SimpleNamespace(db=db, tenant_id=employee.tenant_id, now=NOW)
        assert events.invite(ctx, event.id) == invited


def test_training_counts_during_notice(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    asked: list[Any] = []
    source = workforce_leave.CoursesDone(
        code="made_up", of=lambda _db, _tenant, person: asked.append(person) or []
    )
    skill = SimpleNamespace(code="fibre", id=uuid4())
    real = db.scalars
    monkeypatch.setattr(workforce_leave, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(workforce_leave, "active_contributions", lambda _: (source,))
    monkeypatch.setattr(
        db,
        "scalars",
        lambda query: [skill] if "workforce" in str(query) else real(query),
    )
    workforce_leave.skills_from_training(db, employee.tenant_id, NOW)
    assert asked == [employee.party_id]


def test_a_grievance_still_offers_who_is_ticked_after_they_left(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = _leaving(db, last=WED - timedelta(days=9))
    monkeypatch.setattr(grievance.person_now, "person_now", lambda *a: None)
    monkeypatch.setattr(grievance, "handlers", lambda *a: [])
    monkeypatch.setattr(grievance, "_above_staff", lambda *a: [])
    case: Any = SimpleNamespace(
        id=uuid4(), tenant_id=gone.tenant_id, employee_id=uuid4()
    )
    assert grievance._offered(db, case) == []
    db.add(
        GrievancePerson(
            id=uuid4(),
            tenant_id=gone.tenant_id,
            grievance_id=case.id,
            employee_id=gone.id,
            role="shut",
            why="ticked",
            added_by_party_id=uuid4(),
        )
    )
    db.flush()
    assert grievance._offered(db, case) == [gone]


def test_a_recruiter_under_notice_still_recruits(db: Session) -> None:
    employee = _leaving(db)
    opening = uuid4()
    db.add(
        OpeningRecruiter(
            tenant_id=employee.tenant_id,
            opening_id=opening,
            employee_id=employee.id,
            created_on=WED,
        )
    )
    db.flush()
    found = recruitment.recruiter_persons(db, employee.tenant_id, opening)
    assert found == {employee.party_id}


def test_a_proposed_role_is_shown_during_notice(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    monkeypatch.setattr(job_roles, "_road", lambda: SimpleNamespace(roles=None))
    monkeypatch.setattr(job_roles, "signs_in", lambda *a: False)
    monkeypatch.setattr(job_roles, "_waiting", lambda *a: [])
    ctx: Any = SimpleNamespace(db=db, tenant_id=employee.tenant_id, now=NOW)
    said = job_roles._proposal(ctx, str(employee.id), limit=10, offset=0)
    assert said


def test_invited_to_sign_in_during_notice(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    employee = _leaving(db)
    sent: list[str] = []
    road = SimpleNamespace(invite=lambda _ctx, _party, address: sent.append(address))
    monkeypatch.setattr(manifest, "active_contributions", lambda point: (road,))
    ctx: Any = SimpleNamespace(db=db, tenant_id=employee.tenant_id)
    manifest._invite(ctx, str(employee.id), {"invite_to": "a@example.com"})
    assert sent == ["a@example.com"]


def test_a_date_is_told_up_to_the_last_day(db: Session) -> None:
    employee = _leaving(db)
    tenant_id = employee.tenant_id
    assert list(staff_dates._staff(db, tenant_id, LAST)) == [employee]
    assert list(staff_dates._staff(db, tenant_id, LAST + timedelta(days=1))) == []
