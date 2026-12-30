"""The hours each person was there to work: their published shifts where they
have any in the period, else the company calendar's day; company days off and
approved leave taken out."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.work_calendar import calendar_for
from dotmac_people import work
from dotmac_people.records import LeaveRequest, LeaveStatus, RotaShift
from dotmac_projects import bind_working_hours
from sqlalchemy import select
from sqlalchemy.orm import Session

_HALF = Decimal("0.5")


def _hours(seconds: float) -> Decimal:
    return Decimal(int(seconds)) / 3600


def working_hours(
    db: Session, tenant_id: UUID, people: Sequence[UUID], first: date, last: date
) -> dict[UUID, Decimal]:
    calendar = calendar_for(db, tenant_id)
    zone = calendar.zone
    a_day = Decimal(calendar.day_end - calendar.day_start) / 60
    found: dict[UUID, Decimal] = {}
    for person in people:
        employee = work.staff_of(db, tenant_id, person)
        begin, end = first, last
        leave: dict[date, Decimal] = {}
        shifts: dict[date, Decimal] = {}
        if employee is not None:
            begin = max(first, employee.date_of_joining)
            end = min(last, employee.date_of_leaving or last)
            for row in db.scalars(
                select(LeaveRequest).where(
                    LeaveRequest.tenant_id == tenant_id,
                    LeaveRequest.employee_id == employee.id,
                    LeaveRequest.status == LeaveStatus.APPROVED,
                    LeaveRequest.from_day <= end,
                    LeaveRequest.until_day >= begin,
                )
            ):
                day = row.from_day
                while day <= row.until_day:
                    leave[day] = _HALF if row.half_day else Decimal(1)
                    day += timedelta(days=1)
            for shift in db.scalars(
                select(RotaShift).where(
                    RotaShift.tenant_id == tenant_id,
                    RotaShift.employee_id == employee.id,
                    RotaShift.status == "published",
                    RotaShift.starts_at >= datetime.combine(begin, time(), zone),
                    RotaShift.starts_at
                    < datetime.combine(end + timedelta(days=1), time(), zone),
                )
            ):
                day = shift.starts_at.astimezone(zone).date()
                long = _hours((shift.ends_at - shift.starts_at).total_seconds())
                shifts[day] = shifts.get(day, Decimal(0)) + long
        if shifts:
            days = {d: h for d, h in shifts.items() if d not in calendar.days_off}
        elif begin <= end:
            days = dict.fromkeys(calendar.working_days(begin, end), a_day)
        else:
            days = {}
        found[person] = sum(
            (h * (1 - leave.get(d, Decimal(0))) for d, h in days.items()), Decimal(0)
        )
    return found


def install() -> None:
    bind_working_hours(working_hours)


__all__ = ["install", "working_hours"]
