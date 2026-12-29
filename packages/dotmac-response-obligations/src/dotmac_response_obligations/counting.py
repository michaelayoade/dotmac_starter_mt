"""Which time counts towards a deadline. Round the clock unless the composing
app installs a company calendar; a due time already stored does not move."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from dotmac_kernel.work_calendar import WorkCalendar
from sqlalchemy.orm import Session

Calendar = Callable[[Session, UUID], WorkCalendar]
_calendar: list[Calendar] = []


def install_calendar(calendar: Calendar | None) -> None:
    _calendar[:] = [] if calendar is None else [calendar]


def calendar_of(db: Session, tenant_id: UUID) -> WorkCalendar | None:
    return _calendar[0](db, tenant_id) if _calendar else None


def after(cal: WorkCalendar | None, start: datetime, seconds: float) -> datetime:
    """The moment ``seconds`` of counted time after ``start``."""
    if cal is None:
        return start + timedelta(seconds=seconds)
    return cal.add_hours(start, max(0.0, seconds) / 3600)


def seconds_between(
    cal: WorkCalendar | None, since: datetime, until: datetime
) -> float:
    if cal is None:
        return (until - since).total_seconds()
    return cal.hours_between(since, until) * 3600


__all__ = ["after", "calendar_of", "install_calendar", "seconds_between"]
