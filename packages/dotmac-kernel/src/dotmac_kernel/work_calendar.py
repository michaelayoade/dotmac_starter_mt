"""Which days and hours count, for every module that sets a deadline.

A company has calendars (office hours, round the clock) and one list of dated
days off. A use names a calendar or takes the default. With none stored:
Monday to Friday, 9 to 17. Times are the company's zone.

A deadline is worked out once and stored by whoever sets it: changing a
calendar moves nothing that was set before.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import CompanyCalendar, CompanyDayOff

#: Ten years: a calendar with every day off must not loop for ever.
_FAR: Final = 3660


@dataclass(frozen=True, slots=True)
class WorkCalendar:
    code: str
    working_weekdays: frozenset[int]
    day_start: int
    day_end: int
    days_off: frozenset[date]
    zone: ZoneInfo

    def is_working(self, day: date) -> bool:
        return day.weekday() in self.working_weekdays and day not in self.days_off

    def move(self, day: date, how: str) -> date:
        """A date on a day off, moved to the working day ``before`` or
        ``after`` it; ``unchanged`` stays."""
        step = timedelta(days={"before": -1, "after": 1, "unchanged": 0}[how])
        for _ in range(_FAR):
            if not step or self.is_working(day):
                return day
            day += step
        raise ValueError(f"calendar {self.code!r} has no working day")

    def add_working_days(self, day: date, days: int) -> date:
        if days < 0:
            raise ValueError("working days are counted forwards")
        for _ in range(_FAR):
            if days == 0:
                return day
            day += timedelta(days=1)
            days -= self.is_working(day)
        raise ValueError(f"calendar {self.code!r} has too few working days")

    def working_days(self, first: date, last: date) -> list[date]:
        every = (first + timedelta(days=n) for n in range((last - first).days + 1))
        return [day for day in every if self.is_working(day)]

    def _window(self, day: date) -> tuple[datetime, datetime]:
        midnight = datetime.combine(day, time(), self.zone)
        return (
            midnight + timedelta(minutes=self.day_start),
            midnight + timedelta(minutes=self.day_end),
        )

    def hours_between(self, since: datetime, until: datetime) -> float:
        """Working hours from one moment to the other; both carry a zone."""
        day, last = (at.astimezone(self.zone).date() for at in (since, until))
        total = timedelta()
        while day <= last:
            if self.is_working(day):
                opens, closes = self._window(day)
                total += max(min(closes, until) - max(opens, since), timedelta())
            day += timedelta(days=1)
        return total / timedelta(hours=1)

    def add_hours(self, since: datetime, hours: float) -> datetime:
        """The moment ``hours`` working hours after ``since``."""
        if hours < 0:
            raise ValueError("working hours are counted forwards")
        left = timedelta(hours=hours)
        day = since.astimezone(self.zone).date()
        for _ in range(_FAR):
            if self.is_working(day):
                opens, closes = self._window(day)
                start = max(opens, since)
                if start < closes:
                    if left <= closes - start:
                        return start + left
                    left -= closes - start
            day += timedelta(days=1)
        raise ValueError(f"calendar {self.code!r} has too few working hours")


def _audit(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    action: str,
    entity_id: str,
    said: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=str(actor_id),
        action=action,
        entity_type="calendar",
        entity_id=entity_id,
        details=said,
    )


def calendars(db: Session, tenant_id: UUID) -> list[CompanyCalendar]:
    return list(
        db.scalars(
            select(CompanyCalendar)
            .where(CompanyCalendar.tenant_id == tenant_id)
            .order_by(CompanyCalendar.code)
        )
    )


def days_off(
    db: Session, tenant_id: UUID, since: date | None = None
) -> list[CompanyDayOff]:
    query = select(CompanyDayOff).where(CompanyDayOff.tenant_id == tenant_id)
    if since is not None:
        query = query.where(CompanyDayOff.day >= since)
    return list(db.scalars(query.order_by(CompanyDayOff.day)))


#: Every hour of every day. A company calendar of the same code replaces it.
AROUND_THE_CLOCK = "always"


def calendar_for(db: Session, tenant_id: UUID, code: str = "") -> WorkCalendar:
    """The named calendar, or the company's default. A name that is not there
    is refused: another calendar would date things differently."""
    stored = calendars(db, tenant_id)
    if code:
        row = next((item for item in stored if item.code == code), None)
        if row is None and code == AROUND_THE_CLOCK:
            # always there, so that a use can start with every hour counting
            return WorkCalendar(
                code=code,
                working_weekdays=frozenset(range(7)),
                day_start=0,
                day_end=24 * 60,
                days_off=frozenset(),
                zone=company_zone(db, tenant_id),
            )
        if row is None:
            raise ValueError(f"no calendar {code!r}")
    else:
        row = next((item for item in stored if item.is_default), None)
    observes = True if row is None else row.holidays_off
    off = days_off(db, tenant_id) if observes else []
    return WorkCalendar(
        code="" if row is None else row.code,
        working_weekdays=frozenset(range(5))
        if row is None
        else frozenset(int(part) for part in row.working_days.split(",")),
        day_start=9 * 60 if row is None else row.day_start,
        day_end=17 * 60 if row is None else row.day_end,
        days_off=frozenset(item.day for item in off),
        zone=company_zone(db, tenant_id),
    )


def worked_hours(
    db: Session, tenant_id: UUID, since: datetime, until: datetime
) -> float:
    """Working hours between two moments, by the default calendar."""
    return calendar_for(db, tenant_id).hours_between(since, until)


def save_calendar(
    db: Session,
    *,
    tenant_id: UUID,
    code: str,
    name: str,
    working_weekdays: Sequence[int],
    day_start: int,
    day_end: int,
    holidays_off: bool,
    is_default: bool,
    actor_id: UUID,
) -> CompanyCalendar:
    """Add a calendar, or change the one of this code. None is deleted: uses
    name them."""
    code, name = code.strip(), name.strip()
    worked = sorted(set(working_weekdays))
    if not code or not name or len(code) > 60 or len(name) > 120:
        raise ValueError("a short code and a name")
    if not worked or not set(worked) <= set(range(7)):
        raise ValueError("choose the days that are worked")
    if not 0 <= day_start < day_end <= 1440:
        raise ValueError("the day ends after it starts")
    stored = calendars(db, tenant_id)
    row = next((item for item in stored if item.code == code), None)
    if is_default and row is not None and row.retired_on is not None:
        raise ValueError("a retired calendar is not the default")
    if is_default:
        for other in stored:
            if other is not row and other.is_default:
                other.is_default = False
        db.flush()  # before the new default, which must be the only one
    if row is None:
        row = CompanyCalendar(tenant_id=tenant_id, code=code)
        db.add(row)
    row.name = name
    row.working_days = ",".join(str(day) for day in worked)
    row.day_start, row.day_end = day_start, day_end
    row.holidays_off, row.is_default = holidays_off, is_default
    db.flush()
    _audit(
        db,
        tenant_id,
        actor_id,
        "calendar.save",
        code,
        {
            "working_days": row.working_days,
            "day_start": day_start,
            "day_end": day_end,
            "holidays_off": holidays_off,
            "default": is_default,
        },
    )
    return row


def set_day_off(
    db: Session, *, tenant_id: UUID, day: date, name: str, actor_id: UUID
) -> None:
    """Add a day off or rename it; with no name, take it away."""
    row = db.scalar(
        select(CompanyDayOff).where(
            CompanyDayOff.tenant_id == tenant_id, CompanyDayOff.day == day
        )
    )
    said = name.strip()[:120]
    if not said:
        if row is None:
            raise ValueError("no such day off")
        db.delete(row)
    elif row is None:
        db.add(CompanyDayOff(tenant_id=tenant_id, day=day, name=said))
    else:
        row.name = said
    db.flush()
    _audit(db, tenant_id, actor_id, "calendar.day_off", day.isoformat(), {"name": said})


__all__ = [
    "WorkCalendar",
    "calendar_for",
    "calendars",
    "days_off",
    "save_calendar",
    "set_day_off",
    "worked_hours",
]
