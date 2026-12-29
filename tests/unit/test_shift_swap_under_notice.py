"""A colleague who has not left can be asked to swap, and the decision goes by
the day of the shift (D-1720). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_people import planning, work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import RotaShift, Suspension
from sqlalchemy.orm import Session

from tests.unit import test_people_leave as leave

db = leave.db
#: A Wednesday.
WED = date(2030, 3, 6)


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work, "day_of", lambda _db, tenant: WED)
    monkeypatch.setattr(planning, "company_zone", lambda *_: UTC)
    monkeypatch.setattr(planning, "_not_begun", lambda shift: None)


def _two(db: Session, shift_day: date) -> tuple[Employee, RotaShift]:
    """A colleague, and somebody else's shift on ``shift_day``."""
    tenant = leave._tenant(db)
    mine, _ = leave._staff(db, tenant)
    colleague, _ = leave._staff(db, tenant)
    party = db.get(leave.Party, colleague.party_id)
    party.email = "colleague@example.com"
    starts = datetime(shift_day.year, shift_day.month, shift_day.day, 12, tzinfo=UTC)
    shift = RotaShift(
        tenant_id=tenant.id,
        employee_id=mine.id,
        starts_at=starts,
        ends_at=starts + timedelta(hours=4),
    )
    db.add(shift)
    db.flush()
    return colleague, shift


def _ask(shift: RotaShift) -> object:
    value = SimpleNamespace(values={"colleague": "colleague@example.com"})
    (swap,) = planning._ask_swap(None, shift, value, None)
    return swap


def _notice(db: Session, colleague: Employee, last: date) -> None:
    colleague.status = EmployeeStatus.RESIGNED
    colleague.date_of_leaving = last
    db.flush()


def test_under_notice_is_asked_and_takes_a_shift_before_the_last_day(
    db: Session,
) -> None:
    colleague, shift = _two(db, WED + timedelta(days=1))
    _notice(db, colleague, WED + timedelta(days=5))
    planning._swap(db, _ask(shift), None, uuid4())
    assert shift.employee_id == colleague.id


def test_a_shift_after_the_last_day_is_refused(db: Session) -> None:
    colleague, shift = _two(db, WED + timedelta(days=9))
    _notice(db, colleague, WED + timedelta(days=5))
    with pytest.raises(ConflictError, match="doesn't work that day"):
        planning._swap(db, _ask(shift), None, uuid4())


def test_suspended_is_asked_and_the_decider_is_refused(db: Session) -> None:
    colleague, shift = _two(db, WED + timedelta(days=1))
    colleague.status = EmployeeStatus.SUSPENDED
    db.add(
        Suspension(
            tenant_id=shift.tenant_id,
            employee_id=colleague.id,
            from_day=WED,
            until_day=None,
            with_pay=True,
            explanation="made up",
        )
    )
    db.flush()
    swap = _ask(shift)
    with pytest.raises(ConflictError, match="doesn't work that day"):
        planning._swap(db, swap, None, uuid4())


def test_who_has_left_is_not_known(db: Session) -> None:
    colleague, shift = _two(db, WED + timedelta(days=1))
    _notice(db, colleague, WED - timedelta(days=1))
    with pytest.raises(ConflictError, match="known by that e-mail"):
        _ask(shift)
