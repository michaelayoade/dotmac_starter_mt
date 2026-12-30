"""Draft shifts made from a shift pattern. Nothing is published by itself."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from dotmac_kernel.display import company_zone
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.contracts import PeopleError
from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, LeaveStatus, RotaPattern, RotaShift

_DAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
#: one press makes at most this many days for one person
_LONGEST = 92


def _clock(said: str) -> time:
    try:
        return datetime.strptime(said.strip(), "%H:%M").time()
    except ValueError:
        raise PeopleError("The pattern's hours are written like 08:30.") from None


def on_shift(
    db: Session,
    tenant_id: UUID,
    person_party_id: UUID,
    starts_at: datetime,
    ends_at: datetime,
) -> bool | None:
    """Whether a published shift of this person covers the time; None where the
    person has no shift planned at all, so nothing is to be said."""
    theirs = (
        select(RotaShift.id)
        .join(Employee, Employee.id == RotaShift.employee_id)
        .where(
            RotaShift.tenant_id == tenant_id,
            Employee.tenant_id == tenant_id,
            Employee.party_id == person_party_id,
            RotaShift.status == "published",
        )
    )
    if db.scalar(theirs.limit(1)) is None:
        return None
    covering = theirs.where(
        RotaShift.starts_at <= starts_at, RotaShift.ends_at >= ends_at
    )
    return db.scalar(covering.limit(1)) is not None


def shifts_after_the_end(db: Session, tenant_id: UUID) -> list[tuple[UUID, date]]:
    """Published shifts after the last day of somebody's employment, each with
    that day."""
    zone = company_zone(db, tenant_id)
    rows = db.execute(
        select(RotaShift.id, RotaShift.starts_at, Employee.date_of_leaving)
        .join(
            Employee,
            (Employee.tenant_id == RotaShift.tenant_id)
            & (Employee.id == RotaShift.employee_id),
        )
        .where(
            RotaShift.tenant_id == tenant_id,
            RotaShift.status == "published",
            Employee.date_of_leaving.is_not(None),
        )
    ).all()
    return [
        (shift, last)
        for shift, starts, last in rows
        if starts.astimezone(zone).date() > last
    ]


def plan_shifts(
    db: Session,
    *,
    tenant_id: UUID,
    employee_id: UUID,
    pattern_id: UUID,
    first: date,
    last: date,
) -> int:
    """A draft shift for every day of the pattern, except a day of approved
    leave and hours that already hold a shift; how many were made."""
    employee = db.get(Employee, employee_id, with_for_update=True)
    pattern = db.get(RotaPattern, pattern_id)
    if employee is None or employee.tenant_id != tenant_id:
        raise PeopleError("This person is not on the staff.")
    if pattern is None or pattern.tenant_id != tenant_id or not pattern.is_active:
        raise PeopleError("That shift pattern is not there.")
    if last < first or (last - first).days >= _LONGEST:
        raise PeopleError(f"Plan from 1 to {_LONGEST} days at a time.")
    starts, ends = _clock(pattern.starts), _clock(pattern.ends)
    zone = company_zone(db, tenant_id)
    away = db.execute(
        select(LeaveRequest.from_day, LeaveRequest.until_day).where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status == LeaveStatus.APPROVED,
            LeaveRequest.until_day >= first,
            LeaveRequest.from_day <= last,
        )
    ).all()
    made = 0
    on = first
    while on <= last:
        day, on = on, on + timedelta(days=1)
        if not getattr(pattern, _DAYS[day.weekday()]):
            continue
        if day < employee.date_of_joining or (
            employee.date_of_leaving is not None and day > employee.date_of_leaving
        ):
            continue
        if any(begin <= day <= until for begin, until in away):
            continue
        start = datetime.combine(day, starts, zone).astimezone(UTC)
        end = datetime.combine(
            day if ends > starts else day + timedelta(days=1), ends, zone
        ).astimezone(UTC)
        if db.scalar(
            select(RotaShift.id)
            .where(
                RotaShift.tenant_id == tenant_id,
                RotaShift.employee_id == employee.id,
                RotaShift.status != "cancelled",
                RotaShift.starts_at < end,
                RotaShift.ends_at > start,
            )
            .limit(1)
        ):
            continue
        db.add(
            RotaShift(
                tenant_id=tenant_id,
                employee_id=employee.id,
                starts_at=start,
                ends_at=end,
            )
        )
        db.flush()
        made += 1
    return made
