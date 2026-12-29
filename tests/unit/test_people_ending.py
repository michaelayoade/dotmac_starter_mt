"""An ordered ending moved or taken back while access is still open (not run)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_people import ending, work
from dotmac_people.records import Ending
from sqlalchemy.orm import Session

from tests.unit.test_people_leave import _staff, _tenant, db  # noqa: F401


def _today() -> date:
    """The day of a company that has set no time zone: world time."""
    return datetime.now(UTC).date()


@pytest.fixture(autouse=True)
def _company_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work, "day_of", lambda _db, tenant: _today())
    monkeypatch.setattr(work, "_roads", lambda: ())
    monkeypatch.setattr(work, "start_list", lambda *args: None)
    monkeypatch.setattr(ending, "_bring_back_shifts", lambda *args: None)


def _ordered(db: Session, days: int = 10):  # noqa: F811
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    who = {"tenant_id": tenant.id, "actor": uuid4(), "employee_id": employee.id}
    period = work.end_employment(
        db,
        **who,
        last_day=_today() + timedelta(days=days),
        how=Ending.RESIGNED,
        reason="made up",
    )
    return employee, period, who


def test_access_follows_a_moved_day(db: Session) -> None:  # noqa: F811
    employee, period, who = _ordered(db)
    later = _today() + timedelta(days=30)
    ending.move(db, **who, last_day=later, why="agreed")
    assert period.ended_on == employee.date_of_leaving == later
    found = work.close_due(
        db, tenant_id=who["tenant_id"], on=_today() + timedelta(days=20)
    )
    assert found.done == 0 and period.closed_at is None


def test_a_day_changed_elsewhere_is_followed(db: Session) -> None:  # noqa: F811
    employee, period, who = _ordered(db)
    employee.date_of_leaving = _today() + timedelta(days=30)
    db.flush()
    work.close_due(db, tenant_id=who["tenant_id"], on=_today() + timedelta(days=20))
    assert period.closed_at is None
    assert period.ended_on == employee.date_of_leaving


def test_taking_back_returns_the_person(db: Session) -> None:  # noqa: F811
    employee, period, who = _ordered(db)
    ending.take_back(db, **who, why="stays")
    assert employee.date_of_leaving is None
    assert employee.status == "ACTIVE"
    assert period.taken_back_at is not None
    with pytest.raises(work.Refused):
        ending.move(db, **who, last_day=_today(), why="again")


def test_a_reason_is_needed_and_nobody_changes_their_own(
    db: Session,  # noqa: F811
) -> None:
    employee, _, who = _ordered(db)
    with pytest.raises(work.Refused):
        ending.take_back(db, **who, why="  ")
    with pytest.raises(work.Refused):
        ending.take_back(db, **{**who, "actor": employee.party_id}, why="me")


def test_access_stays_through_the_last_day_unless_closed_now(
    db: Session,  # noqa: F811
) -> None:
    employee, period, who = _ordered(db, days=0)
    assert period.closed_at is None
    with pytest.raises(work.Refused):
        ending.move(db, **who, last_day=_today(), why="", close_now=True)
    ending.move(db, **who, last_day=_today(), why="made up", close_now=True)
    assert period.closed_at is not None


def test_two_leavers_no_road_closes_do_not_stop_the_day(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def nobody() -> tuple[object, ...]:
        raise work.Refused("No road closes this person's access; it can't be ended.")

    tenant = _tenant(db)
    for _ in range(2):
        employee, _ = _staff(db, tenant)
        work.end_employment(
            db,
            tenant_id=tenant.id,
            actor=uuid4(),
            employee_id=employee.id,
            last_day=_today() + timedelta(days=1),
            how=Ending.RESIGNED,
            reason="made up",
        )
    monkeypatch.setattr(work, "_roads", nobody)
    found = work.close_due(db, tenant_id=tenant.id, on=_today() + timedelta(days=2))
    assert (found.done, found.failed) == (0, 2)
