"""Moving or taking back an ordered ending, while access is still open. What the
ending set aside comes back: the status, the notice, shifts cancelled after the
old day and, when it is taken back, the leaving list. A handover already given
is a decision of its own and stays; the form says it."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_zone
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.leaving import STAFF_LISTS
from dotmac_people.models import Employee
from dotmac_people.planning import publish_shift
from dotmac_people.records import EmploymentPeriod, LeavingNotice, RotaShift
from dotmac_people.staff_standing import follow_standing


def open_period(
    db: Session, tenant_id: UUID, employee_id: UUID
) -> EmploymentPeriod | None:
    """The ordered ending whose access is still open."""
    return db.scalar(
        select(EmploymentPeriod)
        .where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.employee_id == employee_id,
            EmploymentPeriod.closed_at.is_(None),
            EmploymentPeriod.taken_back_at.is_(None),
        )
        .order_by(EmploymentPeriod.ended_on.desc())
        .limit(1)
        .with_for_update()
    )


def _ordered(
    db: Session, tenant_id: UUID, actor: UUID, employee_id: UUID, why: str
) -> tuple[Employee, EmploymentPeriod, str]:
    employee = work._locked(db, tenant_id, employee_id)
    period = open_period(db, tenant_id, employee_id)
    if period is None or employee.status not in work.ENDED:
        raise work.Refused(
            "No ordered ending with access still open. "
            "If access has ended, take them on again."
        )
    if employee.party_id == actor:
        raise work.Refused("Somebody else changes your ending.")
    if not why.strip():
        raise work.Refused("Say why.")
    return employee, period, why.strip()[:400]


def move(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    last_day: date | None,
    why: str,
    close_now: bool = False,
) -> None:
    """A new last day, later or earlier. Access follows it, as ordering it
    would: it ends when the day has ended, or at once with ``close_now``."""
    employee, period, why = _ordered(db, tenant_id, actor, employee_id, why)
    if last_day is None:
        raise work.Refused("Say the new last day.")
    if last_day < employee.date_of_joining:
        raise work.Refused("The last day is before they started.")
    today_here = work.day_of(db, tenant_id)
    if close_now and last_day > today_here:
        raise work.Refused(work.CLOSE_NOW_LATER)
    if employee.returns_on is not None and last_day > employee.returns_on:
        raise work.Refused(
            "They come back before that day. Take the return back first."
        )
    old = period.ended_on
    if last_day == old and not close_now:
        raise work.Refused("That is the last day already.")
    period.ended_on = employee.date_of_leaving = last_day
    period.changed_by_id, period.changed_why = actor, why
    db.flush()
    follow_standing(db, tenant_id, today_here, employee.id)
    _bring_back_shifts(db, employee, last_day)
    work._record(
        db,
        tenant_id,
        actor,
        work.AUDIT_ENDED,
        "employment_period",
        period.id,
        moved_from=str(old),
        moved_to=str(last_day),
    )
    if close_now or last_day < today_here:
        work._close(db, period, employee)


def _as_before(employee: Employee, before: str | None) -> None:
    employee.status = EmployeeStatus(before or EmployeeStatus.ACTIVE)


def take_back(
    db: Session, *, tenant_id: UUID, actor: UUID, employee_id: UUID, why: str
) -> None:
    employee, period, why = _ordered(db, tenant_id, actor, employee_id, why)
    work.drop_return(db, employee, actor)
    _as_before(employee, period.status_before)
    employee.date_of_leaving = None
    period.taken_back_at = datetime.now(UTC)
    period.changed_by_id, period.changed_why = actor, why
    if period.notice_id is not None:
        notice = db.get(LeavingNotice, period.notice_id)
        if notice is not None and notice.tenant_id == tenant_id:
            notice.taken_on = None
    db.flush()
    today_here = work.day_of(db, tenant_id)
    work.follow_suspension(db, employee, today_here)
    work.follow_leave(db, employee, today_here)
    follow_standing(db, tenant_id, today_here, employee.id)
    _bring_back_shifts(db, employee, None)
    for road in active_contributions(STAFF_LISTS):
        if road.stop is not None:  # type: ignore[attr-defined]
            road.stop(db, tenant_id, employee.id)  # type: ignore[attr-defined]
    work._record(
        db,
        tenant_id,
        actor,
        work.AUDIT_ENDED,
        "employment_period",
        period.id,
        taken_back="yes",
    )


def _bring_back_shifts(db: Session, employee: Employee, last: date | None) -> None:
    """Shifts still ahead that only the ending cancelled and that no longer
    fall after it are planned again, unless their hours are taken since."""
    zone = company_zone(db, employee.tenant_id)
    theirs = (
        RotaShift.tenant_id == employee.tenant_id,
        RotaShift.employee_id == employee.id,
    )
    for shift in db.scalars(
        select(RotaShift)
        .where(
            *theirs,
            RotaShift.status == "cancelled",
            RotaShift.dropped_with_ending.is_(True),
            RotaShift.starts_at > datetime.now(UTC),
        )
        .with_for_update()
    ):
        if last is not None and shift.starts_at.astimezone(zone).date() > last:
            continue
        if db.scalar(
            select(RotaShift.id)
            .where(
                *theirs,
                RotaShift.status != "cancelled",
                RotaShift.starts_at < shift.ends_at,
                RotaShift.ends_at > shift.starts_at,
            )
            .limit(1)
        ):
            continue
        _plan_again(db, shift)


def _plan_again(db: Session, dropped: RotaShift) -> None:
    """A cancelled shift stays cancelled: a new one is planned for the same
    hours, published if the dropped one was."""
    # imported here: the manifest stands on this file
    from dotmac_people.manifest import module

    dropped.dropped_with_ending = False
    shift = RotaShift(
        tenant_id=dropped.tenant_id,
        employee_id=dropped.employee_id,
        starts_at=dropped.starts_at,
        ends_at=dropped.ends_at,
    )
    db.add(shift)
    db.flush()
    if dropped.was_published:
        with acting(db, module, RotaShift, "publish", cause="ending_moved"):
            shift.status, shift.was_published = "published", True
        publish_shift(db, shift)


__all__ = ["move", "open_period", "take_back"]
