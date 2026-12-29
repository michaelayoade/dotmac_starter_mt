"""A forgotten check-out asked and decided (not run)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

import pytest
from dotmac_people import work
from dotmac_people.records import AttendanceCorrection, AttendanceDay
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_people_leave import _staff, _tenant, db  # noqa: F401


def _today() -> date:
    """The day of a company that has set no time zone: world time."""
    return datetime.now(UTC).date()


def test_only_what_was_not_noted_is_filled(db: Session) -> None:  # noqa: F811
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    on = _today() - timedelta(days=1)
    ask = {
        "tenant_id": tenant.id,
        "actor": employee.party_id,
        "first": on,
        "last": on,
        "explanation": "forgot",
    }
    work.ask_correction(db, **ask, came=time(9), left=time(17))
    work.ask_correction(db, **ask, left=time(18))
    first, second = db.scalars(
        select(AttendanceCorrection).order_by(AttendanceCorrection.created_at)
    ).all()
    decide = {
        "tenant_id": tenant.id,
        "actor": uuid4(),
        "approve": True,
        "any_of": True,
        "manager": False,
    }
    work.decide_correction(db, **decide, correction_id=first.id)
    day = db.scalars(select(AttendanceDay)).one()
    assert day.came_at is not None and day.left_at is not None
    with pytest.raises(work.Refused):
        work.decide_correction(db, **decide, correction_id=second.id)
