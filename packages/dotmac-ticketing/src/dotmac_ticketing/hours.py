"""The company's working hours between two moments, as ticketing counts them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy.orm import Session

#: ``hours(db, tenant_id, since, until)``: working hours between two moments, by
#: the calendar ticket deadlines count with. Without one: the company's calendar.
WorkingHours = Callable[[Session, UUID, datetime, datetime], float]
_HOURS: list[WorkingHours] = []


def bind_working_hours(hours: WorkingHours) -> None:
    _HOURS[:] = [hours]


def working_hours(
    db: Session, tenant_id: UUID, since: datetime, until: datetime
) -> float:
    since, until = (
        at if at.tzinfo else at.replace(tzinfo=UTC) for at in (since, until)
    )
    if _HOURS:
        return _HOURS[0](db, tenant_id, since, until)
    return calendar_for(db, tenant_id, "").hours_between(since, until)


__all__ = ["WorkingHours", "bind_working_hours", "working_hours"]
