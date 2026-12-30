"""Leave, attendance and the end of an employment.

Every function works in the caller's transaction and locks the staff member
first, so two requests can't both spend the same days. Who is asking is a party
id from the signed-in session; rights are asked by the caller and said here as
yes or no.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import access_holds
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.models import Party
from dotmac_kernel.person_picture import person_picture_road
from dotmac_kernel.role_rights import has_super_role, is_super_administrator
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_people import work_places
from dotmac_people.contracts import EmployeeStatus, PeopleError
from dotmac_people.leaving import (
    LEAVE_ROADS,
    LEAVER_ROADS,
    PAID_ROADS,
    SIGN_IN_ROADS,
    STAFF_LISTS,
)
from dotmac_people.models import Department, Employee
from dotmac_people.names import repair as repair_names
from dotmac_people.own_work import note_own, second_person
from dotmac_people.records import (
    AttendanceAsk,
    AttendanceCorrection,
    AttendanceDay,
    Attended,
    Cause,
    CorrectionStatus,
    EmploymentContract,
    EmploymentPeriod,
    Ending,
    Giver,
    LeaveMovement,
    LeaveRequest,
    LeaveStatus,
    LeaveType,
    LeavingNotice,
    NotedBy,
    Suspension,
)
from dotmac_people.service import employee_for_person, take_on
from dotmac_people.service import left as tell_left
from dotmac_people.settings import (
    ASK_LOCATION,
    LEAVE_AFTER_MONTHS,
    NIGHT_HOURS,
    TELL_LEAVE,
    TELL_NOTICE,
    WAIT_FOR_RETURN,
)
from dotmac_people.staff_standing import follow_standing

AUDIT_ASKED = "people.leave.ask"
AUDIT_MOVED = "people.leave.move"
AUDIT_CORRECTION = "people.attendance.correct"
AUDIT_ENDED = "people.employment.end"
AUDIT_RETURN = "people.employment.return"
AUDIT_NOTICE = "people.notice.change"
AUDIT_SUSPENDED = "people.suspension.change"
AUDIT_ACCESS_ENDED = "people.employment.access_end"

_LONGEST = timedelta(days=366)
_GRANTED = (Cause.GRANT, Cause.BROUGHT, Cause.CORRECTION, Cause.ENDED, Cause.PAID)
_STATUS_OF = {
    Ending.RESIGNED: EmployeeStatus.RESIGNED,
    Ending.TERMINATED: EmployeeStatus.TERMINATED,
    Ending.RETIRED: EmployeeStatus.RETIRED,
}
#: The statuses an ended employment leaves.
ENDED: Final = tuple(_STATUS_OF.values())

CLOSE_NOW_LATER: Final = (
    "Access closes now only on the last day: make today the last day first."
)

HAS_STARTED: Final = "Their start day has come: say the last day instead."
EARLIER_RUNS: Final = "Their earlier employment runs until {day}: say this after it."

_log = logging.getLogger(__name__)


class Refused(PeopleError):
    """Said to the person as it is."""


def day_of(db: Session, tenant_id: UUID) -> date:
    """Today as the company counts days: an ending follows this, not UTC."""
    return company_day(db, tenant_id, datetime.now(UTC))


def _record(
    db: Session,
    tenant_id: UUID,
    actor: UUID | None,
    action: str,
    entity: str,
    entity_id: UUID,
    **details: object,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor,
        actor_type="user" if actor else "service",
        actor_id=str(actor) if actor else "people",
        action=action,
        entity_type=entity,
        entity_id=str(entity_id),
        details=dict(details),
    )


# ── who ─────────────────────────────────────────────────────────────────────


def works_here(employee: Employee, on: date) -> bool:
    """Still employed on that day, whatever was ordered for later."""
    if employee.status in (EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE):
        return True
    ends = employee.date_of_leaving
    return ends is not None and ends >= on and employee.status in _STATUS_OF.values()


def staff_of(db: Session, tenant_id: UUID, party_id: UUID) -> Employee | None:
    return db.scalar(
        select(Employee).where(
            Employee.tenant_id == tenant_id, Employee.party_id == party_id
        )
    )


def staff_record(db: Session, employee_id: UUID) -> Employee | None:
    """By its id. The caller holds an id its own company's row gave it."""
    return db.get(Employee, employee_id)


def _locked(db: Session, tenant_id: UUID, employee_id: UUID) -> Employee:
    row = db.scalar(
        select(Employee)
        .where(Employee.tenant_id == tenant_id, Employee.id == employee_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise Refused("This person is not on the staff.")
    return row


def department_of_person(db: Session, tenant_id: UUID, party_id: UUID) -> UUID | None:
    """For approvals and escalations: the department of a person on the staff."""
    employee = staff_of(db, tenant_id, party_id)
    if employee is None or not works_here(employee, day_of(db, tenant_id)):
        return None
    return db.scalar(
        select(Department.id).where(
            Department.tenant_id == tenant_id, Department.id == employee.department_id
        )
    )


def manager_to_ask(db: Session, tenant_id: UUID, party_id: UUID) -> UUID | None:
    """Their manager by position, never themselves."""
    from dotmac_people.queries import leader_to_ask  # here: queries reads work

    employee = employee_for_person(db, scope=TenantScope(tenant_id), party_id=party_id)
    if employee is None:
        return None
    found = leader_to_ask(db, tenant_id, employee.employee_id, day_of(db, tenant_id))
    return None if found is None else found.party_id


# ── leave ───────────────────────────────────────────────────────────────────


def working_days(
    db: Session, tenant_id: UUID, first: date, last: date, *, holidays: bool = True
) -> list[date]:
    """The days between that the company works, by its calendar. With
    ``holidays=False`` its dated days off are counted too."""
    calendar = calendar_for(db, tenant_id)
    off = calendar.days_off if holidays else frozenset()
    every = (first + timedelta(days=n) for n in range((last - first).days + 1))
    return [
        d for d in every if d.weekday() in calendar.working_weekdays and d not in off
    ]


def balance(
    db: Session, tenant_id: UUID, employee_id: UUID, leave_type_id: UUID, year: int
) -> Decimal:
    """What the movements add up to. Nothing else holds a balance."""
    total = db.scalar(
        select(sa.func.sum(LeaveMovement.days)).where(
            LeaveMovement.tenant_id == tenant_id,
            LeaveMovement.employee_id == employee_id,
            LeaveMovement.leave_type_id == leave_type_id,
            LeaveMovement.year == year,
        )
    )
    return Decimal(total or 0)


def _waiting(
    db: Session, tenant_id: UUID, employee_id: UUID, leave_type_id: UUID, year: int
) -> Decimal:
    rows = db.scalars(
        select(LeaveRequest).where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.leave_type_id == leave_type_id,
            LeaveRequest.status == LeaveStatus.SUBMITTED,
        )
    )
    return sum((r.days for r in rows if r.from_day.year == year), Decimal(0))


def _months_after(start: date, months: int) -> date:
    month = start.month - 1 + months
    year, month = start.year + month // 12, month % 12 + 1
    for last in (start.day, 30, 29, 28):
        try:
            return date(year, month, last)
        except ValueError:
            continue
    raise ValueError("no such day")


def _posts_passed(
    db: Session, tenant_id: UUID, employee_id: UUID, upto: UUID | None
) -> None:
    """A request just put to ``upto`` may have passed an empty post."""
    from dotmac_people.empty_posts import tell_hr  # here: queries reads work

    tell_hr(db, tenant_id, employee_id, upto)


def ask_leave(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    leave_type_id: UUID,
    first: date,
    last: date,
    half_day: bool = False,
    reason: str = "",
) -> LeaveRequest:
    employee = _locked(db, tenant_id, employee_id)
    kind = db.scalar(
        select(LeaveType).where(
            LeaveType.tenant_id == tenant_id, LeaveType.id == leave_type_id
        )
    )
    if kind is None or not kind.active:
        raise Refused("Choose a kind of leave.")
    if last < first or last - first > _LONGEST or first.year != last.year:
        raise Refused("Choose dates within one year.")
    if half_day and first != last:
        raise Refused("A half day is one date.")
    if not works_here(employee, last):
        raise Refused("The employment does not cover these dates.")
    probation = employee.probation_end_date
    if kind.not_in_probation and probation is not None and first <= probation:
        raise Refused("This leave is not given during probation.")
    months = resolve(db, LEAVE_AFTER_MONTHS, tenant_id=tenant_id)
    if first < _months_after(employee.date_of_joining, months):
        raise Refused("Too early after joining for leave.")
    if db.scalar(
        select(LeaveRequest.id).where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee_id,
            LeaveRequest.status.in_((LeaveStatus.SUBMITTED, LeaveStatus.APPROVED)),
            LeaveRequest.from_day <= last,
            LeaveRequest.until_day >= first,
        )
    ):
        raise Refused("Leave is already asked for some of these dates.")
    counted = working_days(
        db, tenant_id, first, last, holidays=not kind.counts_holidays
    )
    if not counted:
        raise Refused("There is no working day in these dates.")
    days = Decimal("0.5") if half_day else Decimal(len(counted))
    if not kind.unpaid:
        left = balance(db, tenant_id, employee_id, leave_type_id, first.year)
        left -= _waiting(db, tenant_id, employee_id, leave_type_id, first.year)
        if days > left:
            raise Refused("Not enough days are left.")
    row = LeaveRequest(
        tenant_id=tenant_id,
        employee_id=employee_id,
        leave_type_id=leave_type_id,
        from_day=first,
        until_day=last,
        days=days,
        half_day=half_day,
        status=LeaveStatus.SUBMITTED,
        reason=reason.strip()[:400] or None,
        asked_party_id=manager_to_ask(db, tenant_id, employee.party_id),
    )
    db.add(row)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_ASKED, "leave_request", row.id)
    _posts_passed(db, tenant_id, employee.id, row.asked_party_id)
    return row


def _source(request_id: UUID) -> str:
    return f"people.leave:{request_id}"


def follow_leave(db: Session, employee: Employee, on: date) -> bool:
    """ "On leave" says what approved leave says for that day, and nothing else
    does. Half a day is not a day away."""
    if employee.status not in (EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE):
        return False
    away = db.scalar(
        select(LeaveRequest.id)
        .where(
            LeaveRequest.tenant_id == employee.tenant_id,
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status == LeaveStatus.APPROVED,
            LeaveRequest.half_day.is_(False),
            LeaveRequest.from_day <= on,
            LeaveRequest.until_day >= on,
        )
        .limit(1)
    )
    now = EmployeeStatus.ON_LEAVE if away else EmployeeStatus.ACTIVE
    if employee.status == now:
        return False
    employee.status = now
    db.flush()
    return True


def _holding(tenant_id: UUID, employee_id: UUID) -> Any:
    """The suspensions that hold some day; one lifted before it began holds none."""
    return select(Suspension).where(
        Suspension.tenant_id == tenant_id,
        Suspension.employee_id == employee_id,
        Suspension.never_held.is_(False),
    )


def follow_suspension(db: Session, employee: Employee, on: date) -> bool:
    """ "Suspended" while a suspension covers the day. Who was never given one
    keeps the status they have."""
    held = db.scalars(_holding(employee.tenant_id, employee.id)).all()
    if not held:
        return False
    now = any(
        row.from_day <= on and (row.until_day is None or row.until_day >= on)
        for row in held
    )
    if now and employee.status in (EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE):
        employee.status = EmployeeStatus.SUSPENDED
    elif not now and employee.status == EmployeeStatus.SUSPENDED:
        employee.status = EmployeeStatus.ACTIVE
    else:
        return False
    db.flush()
    return True


#: The last day of a suspension that runs until it is lifted.
_OPEN_END = date(9998, 12, 31)


def sync_away(db: Session, employee: Employee, on: date) -> None:
    """Whoever keeps who is available learns of the suspensions that are running
    or still to come, and forgets those that are gone."""
    source = f"suspension:{employee.id}"
    rows = db.scalars(_holding(employee.tenant_id, employee.id)).all()
    for road in active_contributions(LEAVE_ROADS):
        road.back(db, employee.tenant_id, source)  # type: ignore[attr-defined]
        for row in rows:
            if row.until_day is None or row.until_day >= on:
                road.away(  # type: ignore[attr-defined]
                    db,
                    employee.tenant_id,
                    employee.party_id,
                    row.from_day,
                    row.until_day or _OPEN_END,
                    source,
                )


def _hold(db: Session, row: Suspension, employee: Employee, actor: UUID) -> None:
    """No right counts and no key works for the days of it; their own record and
    payslips stay readable. It ends by itself."""
    zone = company_zone(db, row.tenant_id)
    first = datetime.combine(row.from_day, time(), zone).astimezone(UTC)
    ends = (
        None
        if row.until_day is None
        else datetime.combine(
            row.until_day + timedelta(days=1), time(), zone
        ).astimezone(UTC)
    )
    if ends is not None and ends <= datetime.now(UTC):
        return
    if has_super_role(db, row.tenant_id, employee.party_id) and not (
        is_super_administrator(db, row.tenant_id, actor)
    ):
        # The suspension is recorded and says what it did not do.
        said = f"{row.explanation} (access not held: a Super administrator's)"
        row.explanation = said[:400]
        db.flush()
        return
    try:
        hold = access_holds.place(
            db,
            tenant_id=row.tenant_id,
            party_id=employee.party_id,
            read_only=True,
            own_only=True,
            reason="Suspended",
            actor_party_id=actor,
            starts_at=first,
            ends_at=ends,
        )
    except access_holds.HoldRefused as refused:
        raise Refused(f"Not suspended: {refused}.") from refused
    row.hold_id = hold.id
    db.flush()


def _unhold(db: Session, row: Suspension, actor: UUID | None) -> None:
    if row.hold_id is not None:
        access_holds.lift(
            db, tenant_id=row.tenant_id, hold_id=row.hold_id, actor_party_id=actor
        )
        row.hold_id = None
        db.flush()


def suspend(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    from_day: date,
    until_day: date | None,
    with_pay: bool,
    explanation: str,
) -> Suspension:
    """Stands somebody down. They get no work and hold no right while it runs.
    Sign-in stays open (`close_sign_in` is its own step), so their own payslips
    stay readable."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.party_id == actor:
        raise Refused("Somebody else suspends you.")
    if employee.status in _STATUS_OF.values():
        raise Refused("This employment has already ended.")
    if not explanation.strip() or (until_day is not None and until_day < from_day):
        raise Refused("Say why, and a last day not before the first.")
    row = Suspension(
        tenant_id=tenant_id,
        employee_id=employee.id,
        from_day=from_day,
        until_day=until_day,
        with_pay=with_pay,
        explanation=explanation.strip()[:400],
    )
    db.add(row)
    db.flush()
    _hold(db, row, employee, actor)
    follow_suspension(db, employee, day_of(db, tenant_id))
    follow_standing(db, tenant_id, day_of(db, tenant_id), employee.id)
    sync_away(db, employee, day_of(db, tenant_id))
    _record(db, tenant_id, actor, AUDIT_SUSPENDED, "suspension", row.id)
    from dotmac_people.falls import tell_planner

    tell_planner(db, employee, from_day, until_day, f"suspension:{row.id}")
    if not with_pay:
        pay_told(
            db,
            employee,
            from_day,
            until_day or day_of(db, tenant_id),
            f"suspended:{row.id}",
        )
    return row


def close_sign_in(
    db: Session, *, tenant_id: UUID, actor: UUID, employee_id: UUID
) -> None:
    """Closes a person's sign-in without ending their access for good. It has a
    right of its own, apart from the right to suspend."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.party_id == actor:
        raise Refused("Somebody else closes your sign-in.")
    roads = active_contributions(SIGN_IN_ROADS)
    if not roads:
        raise Refused("No road closes sign-in here.")
    for road in roads:
        road.close(db, tenant_id, actor, employee.party_id)  # type: ignore[attr-defined]


def ask_late_early(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    ask: str,
    on: date,
    explanation: str,
) -> None:
    """Coming late or leaving early, asked for a day."""
    try:
        kind = AttendanceAsk(ask)
    except ValueError:
        raise Refused("Choose which.") from None
    if kind == AttendanceAsk.CORRECTION:
        raise Refused("Choose which.")
    ask_correction(
        db,
        tenant_id=tenant_id,
        actor=actor,
        first=on,
        last=on,
        explanation=explanation,
        ask=kind,
    )


def lift_suspension(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    suspension_id: UUID,
    last_day: date,
    reason: str,
) -> None:
    """The last day it holds. The suspension stays, with the day it was lifted, who
    and why; one lifted before it began holds no day. Sign-in that was closed is
    opened again only where sign-ins are managed."""
    row = db.scalar(
        select(Suspension).where(
            Suspension.tenant_id == tenant_id, Suspension.id == suspension_id
        )
    )
    if row is None:
        raise Refused("That suspension is not there.")
    employee = _locked(db, tenant_id, row.employee_id)
    if employee.party_id == actor:
        raise Refused("Somebody else lifts your suspension.")
    if not reason.strip():
        raise Refused("Say why it is lifted.")
    if row.never_held or (row.until_day is not None and row.until_day <= last_day):
        raise Refused("It ends by then already.")
    # their access is lifted by who could have held it: asked before anything
    if (
        row.hold_id is not None
        and has_super_role(db, tenant_id, employee.party_id)
        and not is_super_administrator(db, tenant_id, actor)
    ):
        raise Refused("Only a Super administrator may lift this one.")
    _record(db, tenant_id, actor, AUDIT_SUSPENDED, "suspension", row.id)
    held_to = row.until_day or max(day_of(db, tenant_id), row.from_day)
    row.lifted_on, row.lifted_by = day_of(db, tenant_id), actor
    row.lifted_reason = reason.strip()[:400]
    if last_day < row.from_day:
        row.never_held = True
    else:
        row.until_day = last_day
    db.flush()
    _unhold(db, row, actor)
    if not row.never_held:
        _hold(db, row, employee, actor)
    # One that holds no day no longer says that the status was ever set by it.
    if employee.status == EmployeeStatus.SUSPENDED:
        employee.status = EmployeeStatus.ACTIVE
        db.flush()
    follow_suspension(db, employee, day_of(db, tenant_id))
    follow_standing(db, tenant_id, day_of(db, tenant_id), employee.id)
    sync_away(db, employee, day_of(db, tenant_id))
    if not row.with_pay and held_to > last_day:
        first = max(row.from_day, last_day + timedelta(days=1))
        pay_told(db, employee, first, held_to, f"lifted:{row.id}:{last_day}")


def pay_told(
    db: Session, employee: Employee, first: date, last: date, key: str
) -> None:
    """A decision that changes days already paid: the person is told."""
    for road in active_contributions(PAID_ROADS):
        road.tell(  # type: ignore[attr-defined]
            db,
            employee.tenant_id,
            employee.party_id,
            first,
            last,
            key,
            datetime.now(UTC),
        )


def _tell(db: Session, row: LeaveRequest, employee: Employee, *, away: bool) -> None:
    for road in active_contributions(LEAVE_ROADS):
        if away:
            road.away(  # type: ignore[attr-defined]
                db,
                row.tenant_id,
                employee.party_id,
                row.from_day,
                row.until_day,
                _source(row.id),
            )
        else:
            road.back(db, row.tenant_id, _source(row.id))  # type: ignore[attr-defined]


def _may_decide(
    db: Session,
    actor: UUID,
    employee: Employee,
    asked: UUID | None,
    *,
    any_of: bool,
    manager: bool,
) -> None:
    """The manager asked, with the right to approve, or somebody with the right
    to decide for anyone. Their own, unless a second person is wanted."""
    own = employee.party_id == actor
    if own and second_person(db, employee.tenant_id):
        raise Refused("Somebody else decides this.")
    if not (any_of or (manager and asked == actor)):
        raise Refused("This is not yours to decide.")
    if own:
        note_own(db, employee.tenant_id, actor, "employee", employee.id)


def _move(
    db: Session,
    row: LeaveRequest,
    cause: Cause,
    days: Decimal,
    actor: UUID,
) -> None:
    db.add(
        LeaveMovement(
            tenant_id=row.tenant_id,
            employee_id=row.employee_id,
            leave_type_id=row.leave_type_id,
            year=row.from_day.year,
            days=days,
            cause=cause,
            request_id=row.id,
            made_by=actor,
        )
    )


def _tell_decided(db: Session, row: LeaveRequest, employee: Employee) -> None:
    """The person hears what was decided. No address: no message."""
    if not resolve(db, TELL_LEAVE, tenant_id=row.tenant_id):
        return
    address = db.scalar(
        select(Party.email).where(
            Party.tenant_id == row.tenant_id, Party.id == employee.party_id
        )
    )
    if not address:
        return
    said = "approved" if row.status == LeaveStatus.APPROVED else "refused"
    create_dispatch(
        db,
        row.tenant_id,
        idempotency_key=f"leave-decided:{row.id}",
        on_conflict="return_existing",
        channel="email",
        category="leave",
        address=address,
        subject=f"Your leave was {said}",
        text=f"Your leave from {row.from_day} to {row.until_day} was {said}.\n",
        template_provenance="people:leave_decided",
    )


def move_days(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    leave_type_id: UUID,
    year: int,
    days: Decimal | None,
    cause: Cause,
    note: str = "",
) -> None:
    """Give, bring over or correct days. No amount given: the yearly days of
    that kind. A balance is only ever changed by another row."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.party_id == actor:
        raise Refused("Somebody else changes your own balance.")
    if cause not in _GRANTED:
        raise Refused("Taken and returned days come from requests.")
    kind = db.scalar(
        select(LeaveType).where(
            LeaveType.tenant_id == tenant_id, LeaveType.id == leave_type_id
        )
    )
    if kind is None:
        raise Refused("Choose a kind of leave.")
    if days is None and cause == Cause.GRANT and kind.days_a_year:
        given = db.scalar(
            select(LeaveMovement.id)
            .where(
                LeaveMovement.tenant_id == tenant_id,
                LeaveMovement.employee_id == employee_id,
                LeaveMovement.leave_type_id == leave_type_id,
                LeaveMovement.year == year,
                LeaveMovement.cause == Cause.GRANT,
            )
            .limit(1)
        )
        if given is not None:
            raise Refused("That year's days were already given.")
        days = Decimal(kind.days_a_year)
    if days is None or not days.is_finite() or not days or abs(days) > 366:
        raise Refused("Say how many days.")
    if not 2000 <= year <= 2200:
        raise Refused("Say which year.")
    row = LeaveMovement(
        tenant_id=tenant_id,
        employee_id=employee_id,
        leave_type_id=leave_type_id,
        year=year,
        days=days,
        cause=cause,
        note=note.strip()[:400] or None,
        made_by=actor,
    )
    db.add(row)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_MOVED, "leave_movement", row.id)


# ── attendance ──────────────────────────────────────────────────────────────


def _day_of(
    db: Session, tenant_id: UUID, employee_id: UUID, on: date
) -> AttendanceDay | None:
    return db.scalar(
        select(AttendanceDay).where(
            AttendanceDay.tenant_id == tenant_id,
            AttendanceDay.employee_id == employee_id,
            AttendanceDay.on_day == on,
        )
    )


def asks_location(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, ASK_LOCATION, tenant_id=tenant_id))


def _position(
    db: Session, tenant_id: UUID, position: tuple[str, str] | None
) -> tuple[Decimal | None, Decimal | None]:
    """What the phone said, only where the company asks. A position that is not
    one is not kept: the check still counts and shows none."""
    if position is None or not asks_location(db, tenant_id):
        return None, None
    try:
        latitude, longitude = (Decimal(value) for value in position)
    except ArithmeticError:
        return None, None
    if not (latitude.is_finite() and longitude.is_finite()):
        return None, None
    if abs(latitude) > 90 or abs(longitude) > 180:
        return None, None
    six = Decimal("0.000001")
    return latitude.quantize(six), longitude.quantize(six)


def check(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    leaving: bool,
    position: tuple[str, str] | None = None,
    accuracy: str | None = None,
) -> None:
    """The person's own check in or out, once each a day."""
    own = staff_of(db, tenant_id, actor)
    if own is None:
        raise Refused("You are not on the staff.")
    employee = _locked(db, tenant_id, own.id)
    if not works_here(employee, day_of(db, tenant_id)):
        raise Refused("You are not on the staff.")
    now = datetime.now(UTC)
    latitude, longitude = _position(db, tenant_id, position)
    on = day_of(db, tenant_id)
    row = _day_of(db, tenant_id, employee.id, on)
    if leaving and (row is None or row.came_at is None):
        # A night shift checks out the day after it checked in.
        row = _day_of(db, tenant_id, employee.id, on - timedelta(days=1))
        longest = timedelta(hours=resolve(db, NIGHT_HOURS, tenant_id=tenant_id))
        if (
            row is not None
            and row.came_at is not None
            and row.left_at is None
            and now - _moment(row.came_at) > longest
        ):
            raise Refused("Say when you left yesterday, as a correction.")
    if leaving:
        if row is None or row.came_at is None or row.left_at is not None:
            raise Refused("Check in first.")
        row.left_at = now
        row.left_latitude, row.left_longitude = latitude, longitude
        found = work_places.away(db, employee, latitude, longitude, accuracy)
        row.left_away_metres = found[0] if found else None
    else:
        if row is not None:
            raise Refused("Today is already noted.")
        found = work_places.away(db, employee, latitude, longitude, accuracy)
        db.add(
            AttendanceDay(
                tenant_id=tenant_id,
                employee_id=employee.id,
                on_day=on,
                came_at=now,
                status=Attended.PRESENT,
                noted=NotedBy.SELF,
                came_latitude=latitude,
                came_longitude=longitude,
                came_away_metres=found[0] if found else None,
            )
        )
    db.flush()
    if found:
        work_places.tell_lead(
            db,
            employee,
            manager_to_ask(db, tenant_id, employee.party_id),
            found,
            "out" if leaving else "in",
            now,
        )


def ask_correction(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    first: date,
    last: date,
    explanation: str,
    ask: AttendanceAsk = AttendanceAsk.CORRECTION,
    came: time | None = None,
    left: time | None = None,
) -> None:
    """``came`` and ``left``: a check-in or check-out forgotten on one day."""
    own = staff_of(db, tenant_id, actor)
    if own is None or not works_here(own, first):
        raise Refused("You are not on the staff.")
    if ask != AttendanceAsk.CORRECTION:
        if first != last or first < day_of(db, tenant_id):
            raise Refused("Choose one date, today or later.")
    elif (
        last < first
        or last - first > timedelta(days=31)
        or last > day_of(db, tenant_id)
    ):
        raise Refused("Choose past dates, at most a month.")
    if came is not None or left is not None:
        if ask != AttendanceAsk.CORRECTION or first != last:
            raise Refused("A time is said for one day.")
    if not explanation.strip():
        raise Refused("Say what happened.")
    if came is not None or left is not None:
        _judge_times(db, tenant_id, *_pair(db, tenant_id, own.id, first, came, left))
    row = AttendanceCorrection(
        tenant_id=tenant_id,
        employee_id=own.id,
        from_day=first,
        until_day=last,
        status=CorrectionStatus.SUBMITTED,
        explanation=explanation.strip()[:400],
        came_time=came,
        left_time=left,
        ask=ask,
        asked_party_id=manager_to_ask(db, tenant_id, actor),
    )
    db.add(row)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_CORRECTION, "attendance_correction", row.id)
    _posts_passed(db, tenant_id, own.id, row.asked_party_id)


def decide_correction(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    correction_id: UUID,
    approve: bool,
    any_of: bool,
    manager: bool,
) -> None:
    """Approved, each working day of it is noted present, also one marked
    absent. Any other day already noted stays as it is."""
    row = db.scalar(
        select(AttendanceCorrection)
        .where(
            AttendanceCorrection.tenant_id == tenant_id,
            AttendanceCorrection.id == correction_id,
        )
        .with_for_update()
    )
    if row is None:
        raise Refused("The request is not there.")
    employee = _locked(db, tenant_id, row.employee_id)
    _may_decide(db, actor, employee, row.asked_party_id, any_of=any_of, manager=manager)
    if row.status != CorrectionStatus.SUBMITTED:
        raise Refused("This request is already decided.")
    if approve and row.ask != AttendanceAsk.CORRECTION:
        row.status = CorrectionStatus.APPROVED  # leave to do so; writes no day
    elif approve and (row.came_time is not None or row.left_time is not None):
        _fill_times(db, employee, row)
        row.status = CorrectionStatus.APPROVED
    elif approve:
        for on in working_days(db, tenant_id, row.from_day, row.until_day):
            held = _day_of(db, tenant_id, employee.id, on)
            if held is not None and held.status == Attended.ABSENT:
                held.status, held.noted = Attended.PRESENT, NotedBy.CORRECTION
            elif held is None:
                db.add(
                    AttendanceDay(
                        tenant_id=tenant_id,
                        employee_id=employee.id,
                        on_day=on,
                        status=Attended.PRESENT,
                        noted=NotedBy.CORRECTION,
                    )
                )
        row.status = CorrectionStatus.APPROVED
    else:
        row.status = CorrectionStatus.REFUSED
    row.decided_by, row.decided_at = actor, datetime.now(UTC)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_CORRECTION, "attendance_correction", row.id)
    if row.status == CorrectionStatus.APPROVED and row.ask == AttendanceAsk.CORRECTION:
        key = f"attendance:{row.id}"
        pay_told(db, employee, row.from_day, row.until_day, key)


def _moment(at: datetime) -> datetime:
    """Read back without its zone by some databases: then it is UTC."""
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _pair(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    on: date,
    came_time: time | None,
    left_time: time | None,
) -> tuple[AttendanceDay | None, datetime | None, datetime | None]:
    """``(the day as noted, came said, left said)``. A leaving time at or before
    the coming time, noted or said, is the next day's: a night."""
    zone = company_zone(db, tenant_id)

    def moment(of: date, said: time) -> datetime:
        return datetime.combine(of, said, zone).astimezone(UTC)

    day = _day_of(db, tenant_id, employee_id, on)
    came = None if came_time is None else moment(on, came_time)
    left = None if left_time is None else moment(on, left_time)
    start = (day.came_at if day is not None else None) or came
    if left is not None and start is not None and _moment(left) <= _moment(start):
        left = moment(on + timedelta(days=1), left_time)  # type: ignore[arg-type]
    return day, came, left


def _judge_times(
    db: Session,
    tenant_id: UUID,
    day: AttendanceDay | None,
    came: datetime | None,
    left: datetime | None,
) -> None:
    """The two judged together, with a time that was there already; a noted one
    wins. Asked before saving and again at approval."""
    if any(
        moment is not None and moment > datetime.now(UTC) for moment in (came, left)
    ):
        raise Refused("That time has not come yet.")
    start = (day.came_at if day is not None else None) or came
    end = (day.left_at if day is not None else None) or left
    if start is None or end is None:
        return
    stretch = _moment(end) - _moment(start)
    if stretch <= timedelta(0):
        raise Refused("Left is after came.")
    longest = resolve(db, NIGHT_HOURS, tenant_id=tenant_id)
    if stretch > timedelta(hours=longest):
        raise Refused(
            f"From coming to leaving that is {stretch / timedelta(hours=1):.3g} "
            f"hours; at most {longest}."
        )


def times_asked(db: Session, row: AttendanceCorrection) -> str:
    """For whoever decides: the stretch the request would leave on the day."""
    if row.came_time is None and row.left_time is None:
        return ""
    day, came, left = _pair(
        db,
        row.tenant_id,
        row.employee_id,
        row.from_day,
        row.came_time,
        row.left_time,
    )
    start = (day.came_at if day is not None else None) or came
    end = (day.left_at if day is not None else None) or left
    zone = company_zone(db, row.tenant_id)
    said = [f"{_moment(at).astimezone(zone):%H:%M}" for at in (start, end) if at]
    text = " to ".join(said)
    if start is None or end is None:
        return text
    if _moment(end).astimezone(zone).date() > row.from_day:
        text += " next day"
    hours = (_moment(end) - _moment(start)) / timedelta(hours=1)
    return f"{text}, {hours:.3g} hours"


def _fill_times(db: Session, employee: Employee, asked: AttendanceCorrection) -> None:
    """Only what was not noted is filled; a noted time is never overwritten."""
    day, came, left = _pair(
        db,
        asked.tenant_id,
        employee.id,
        asked.from_day,
        asked.came_time,
        asked.left_time,
    )
    _judge_times(db, asked.tenant_id, day, came, left)
    if day is None:
        db.add(
            AttendanceDay(
                tenant_id=asked.tenant_id,
                employee_id=employee.id,
                on_day=asked.from_day,
                came_at=came,
                left_at=left,
                status=Attended.PRESENT,
                noted=NotedBy.CORRECTION,
            )
        )
        return
    fill_came = came if day.came_at is None else None
    fill_left = left if day.left_at is None else None
    if fill_came is None and fill_left is None:
        raise Refused("That day already has this time noted: refuse the request.")
    day.came_at, day.left_at = fill_came or day.came_at, fill_left or day.left_at
    if day.status == Attended.ABSENT:
        day.status, day.noted = Attended.PRESENT, NotedBy.CORRECTION


# ── leaving ─────────────────────────────────────────────────────────────────


def _roads() -> tuple[object, ...]:
    roads = active_contributions(LEAVER_ROADS)
    if not roads:
        # An employment that ends while sign-in stays open is not ended.
        raise Refused("No road closes this person's access; it can't be ended.")
    return roads


def _standing_notice(
    db: Session, tenant_id: UUID, employee_id: UUID
) -> LeavingNotice | None:
    return db.scalar(
        select(LeavingNotice)
        .where(
            LeavingNotice.tenant_id == tenant_id,
            LeavingNotice.employee_id == employee_id,
            LeavingNotice.withdrawn_on.is_(None),
            LeavingNotice.taken_on.is_(None),
        )
        .with_for_update()
    )


def _notice_days(
    db: Session, tenant_id: UUID, employee_id: UUID, on: date
) -> int | None:
    """What their contract of that day says; None when it says nothing."""
    return db.scalar(
        select(EmploymentContract.notice_days)
        .where(
            EmploymentContract.tenant_id == tenant_id,
            EmploymentContract.employee_id == employee_id,
            EmploymentContract.starts_on <= on,
            (EmploymentContract.ends_on.is_(None)) | (EmploymentContract.ends_on >= on),
        )
        .order_by(EmploymentContract.starts_on.desc())
        .limit(1)
    )


def _tell_manager(
    db: Session, row: LeavingNotice, employee: Employee, said: str
) -> None:
    """No manager or no address: no message."""
    if not resolve(db, TELL_NOTICE, tenant_id=row.tenant_id):
        return
    manager = manager_to_ask(db, row.tenant_id, employee.party_id)
    address = manager and db.scalar(
        select(Party.email).where(Party.tenant_id == row.tenant_id, Party.id == manager)
    )
    if not address:
        return
    create_dispatch(
        db,
        row.tenant_id,
        idempotency_key=f"notice-{said}:{row.id}",
        on_conflict="return_existing",
        channel="email",
        category="leave",
        address=address,
        subject=f"Notice {said}: {employee.employee_name}",
        text=f"{employee.employee_name}: notice {said}, last day {row.last_day}.\n",
        template_provenance="people:notice",
    )


def give_notice(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    given_by: Giver,
    how: Ending,
    given_on: date,
    last_day: date | None = None,
    why_shorter: str = "",
) -> LeavingNotice:
    """The last day is proposed from the contract's notice days; an earlier one
    needs a reason."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.status in _STATUS_OF.values():
        raise Refused("This employment has already ended.")
    if given_on > day_of(db, tenant_id) or given_on < employee.date_of_joining:
        raise Refused("Say the day the notice was given.")
    if _standing_notice(db, tenant_id, employee_id) is not None:
        raise Refused("A notice stands already. Take it back first.")
    days = _notice_days(db, tenant_id, employee_id, given_on)
    proposed = None if days is None else given_on + timedelta(days=days)
    last = last_day or proposed
    if last is None:
        raise Refused("The contract says no notice days. Say the last day.")
    if last < given_on:
        raise Refused("The last day is before the notice.")
    why = why_shorter.strip()[:400]
    if proposed is not None and last < proposed and not why:
        raise Refused(f"The notice runs to {proposed}. Say why it is shorter.")
    row = LeavingNotice(
        tenant_id=tenant_id,
        employee_id=employee_id,
        given_by=given_by,
        how=how,
        given_on=given_on,
        last_day=last,
        why_shorter=why or None,
    )
    db.add(row)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_NOTICE, "leaving_notice", row.id)
    _tell_manager(db, row, employee, "given")
    return row


def take_back_notice(
    db: Session, *, tenant_id: UUID, actor: UUID, notice_id: UUID
) -> None:
    owner = db.scalar(
        select(LeavingNotice.employee_id).where(
            LeavingNotice.tenant_id == tenant_id, LeavingNotice.id == notice_id
        )
    )
    if owner is None:
        raise Refused("The notice is not there.")
    employee = _locked(db, tenant_id, owner)
    row = _standing_notice(db, tenant_id, owner)
    if row is None or row.id != notice_id:
        raise Refused("This notice no longer stands.")
    row.withdrawn_on = day_of(db, tenant_id)
    db.flush()
    _record(db, tenant_id, actor, AUDIT_NOTICE, "leaving_notice", row.id)
    _tell_manager(db, row, employee, "taken back")


def start_list(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    what: str,
    first_day: date,
) -> None:
    """The joining or leaving tasks, where an application composes them."""
    for road in active_contributions(STAFF_LISTS):
        road.start(  # type: ignore[attr-defined]
            db, tenant_id, actor, employee_id, what, first_day
        )


def _still_out(db: Session, tenant_id: UUID, person: UUID) -> bool:
    from dotmac_people.handover import standing  # it imports this module

    return any(s.code == "assets" for s, _, _ in standing(db, tenant_id, person))


def _earlier_runs_until(db: Session, tenant_id: UUID, employee_id: UUID) -> date | None:
    """The last day of an ended employment that has not yet run out."""
    return db.scalar(
        select(func.max(EmploymentPeriod.ended_on)).where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.employee_id == employee_id,
            EmploymentPeriod.closed_at.is_(None),
            EmploymentPeriod.taken_back_at.is_(None),
            EmploymentPeriod.ended_on >= day_of(db, tenant_id),
        )
    )


def end_employment(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    last_day: date | None = None,
    how: Ending | None = None,
    reason: str = "",
    close_now: bool = False,
    did_not_start: bool = False,
) -> EmploymentPeriod:
    """The one way out. A standing notice gives the day, kind and words not said
    here. Access ends when the last day has ended in the company's zone
    (:func:`close_due`), at once when it already has. ``close_now``: on the last
    day itself, the person ordering closes it straight away, with their own
    reason. ``did_not_start``: somebody hired who never comes, said before the
    start day; the last day is the day before it and access ends at once."""
    _roads()
    employee = _locked(db, tenant_id, employee_id)
    if close_now and not reason.strip():
        raise Refused("Say why access closes now.")
    notice = _standing_notice(db, tenant_id, employee_id)
    if notice is not None:
        last_day = last_day or notice.last_day
        how = how or Ending(notice.how)
        reason = reason.strip() or f"Notice given on {notice.given_on}"
    if did_not_start:
        if day_of(db, tenant_id) >= employee.date_of_joining:
            raise Refused(HAS_STARTED)
        # one record a person: closing "at once" would cut the earlier
        # employment's access too
        if running := _earlier_runs_until(db, tenant_id, employee_id):
            raise Refused(EARLIER_RUNS.format(day=running))
        last_day = employee.date_of_joining - timedelta(days=1)
    if last_day is None or how is None:
        raise Refused("Say the last day and the kind of leaving.")
    if employee.party_id == actor:
        raise Refused("Somebody else ends your employment.")
    if employee.status in _STATUS_OF.values():
        raise Refused("This employment has already ended.")
    early = last_day < employee.date_of_joining and not did_not_start
    if early or not reason.strip():
        raise Refused("Say the last day and why.")
    today_here = day_of(db, tenant_id)
    if close_now and not did_not_start and last_day > today_here:
        raise Refused(CLOSE_NOW_LATER)
    if resolve(db, WAIT_FOR_RETURN, tenant_id=tenant_id) and _still_out(
        db, tenant_id, employee.party_id
    ):
        raise Refused("Take back what they hold first.")
    period = EmploymentPeriod(
        tenant_id=tenant_id,
        employee_id=employee.id,
        started_on=employee.date_of_joining,
        ended_on=last_day,
        how=how,
        reason=reason.strip()[:400],
        ordered_by=actor,
        status_before=str(employee.status),
        notice_id=None if notice is None else notice.id,
    )
    db.add(period)
    employee.status, employee.date_of_leaving = _STATUS_OF[how], last_day
    if notice is not None:
        notice.taken_on = day_of(db, tenant_id)
    db.flush()
    follow_standing(db, tenant_id, today_here, employee.id)
    _record(db, tenant_id, actor, AUDIT_ENDED, "employment_period", period.id)
    start_list(db, tenant_id, actor, employee.id, "leaving", today_here)
    if close_now or did_not_start or last_day < today_here:
        _close(db, period, employee)
    return period


def take_on_again(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    back_on: date,
    may_end: bool,
) -> None:
    """A start day that has come takes them on now. A later one is only noted:
    until then they stay as they were, with no post, sign-in or right back."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.party_id == actor:
        raise Refused("Somebody else takes you on again.")
    if employee.returns_on is not None:
        raise Refused(f"They come back on {employee.returns_on}. Take that back first.")
    if employee.status not in ENDED:
        raise Refused("This person has not left.")
    if employee.date_of_leaving is not None and back_on < employee.date_of_leaving:
        raise Refused("That is before their last day.")
    if not may_end and _goes_on(db, employee, back_on):
        # nothing of theirs would be closed: as much as taking the ending back
        raise Refused(
            "Their access is still open and no day lies between: who may end "
            "an employment takes them on again."
        )
    if back_on > day_of(db, tenant_id):
        employee.returns_on, employee.returns_ordered_by = back_on, actor
        db.flush()
        _record(
            db,
            tenant_id,
            actor,
            AUDIT_RETURN,
            "employee",
            employee.id,
            back_on=str(back_on),
        )
    else:
        take_on(db, employee, back_on)
    # made at once, as at hiring, so that it can be prepared
    start_list(db, tenant_id, actor, employee.id, "joining", back_on)


def _goes_on(db: Session, employee: Employee, back_on: date) -> bool:
    """An ending still waits to close, and starting on ``back_on`` would leave no
    day between: what was open stays open."""
    last = employee.date_of_leaving
    if last is None or back_on > last + timedelta(days=1):
        return False
    return (
        db.scalar(
            select(EmploymentPeriod.id)
            .where(
                EmploymentPeriod.tenant_id == employee.tenant_id,
                EmploymentPeriod.employee_id == employee.id,
                EmploymentPeriod.closed_at.is_(None),
                EmploymentPeriod.taken_back_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def take_back_return(
    db: Session, *, tenant_id: UUID, actor: UUID, employee_id: UUID
) -> None:
    """Only what was ordered is taken away: they stay as they are."""
    employee = _locked(db, tenant_id, employee_id)
    if employee.returns_on is None:
        raise Refused("No return is ordered.")
    drop_return(db, employee, actor)


def drop_return(db: Session, employee: Employee, actor: UUID) -> None:
    if employee.returns_on is None:
        return
    employee.returns_on = employee.returns_ordered_by = None
    db.flush()
    for road in active_contributions(STAFF_LISTS):
        if road.stop is not None:  # type: ignore[attr-defined]
            road.stop(db, employee.tenant_id, employee.id, "joining")  # type: ignore[attr-defined]
    _record(
        db,
        employee.tenant_id,
        actor,
        AUDIT_RETURN,
        "employee",
        employee.id,
        taken_back="yes",
    )


def return_due(db: Session, *, tenant_id: UUID, on: date) -> Closed:
    """Take on everybody whose day has come. It runs before ``close_due``, so
    that a return with no day between closes nothing. Where days lay between,
    what the old employment had open is closed first. One that fails stays as
    they were and is tried again."""
    due = db.scalars(
        select(Employee)
        .where(Employee.tenant_id == tenant_id, Employee.returns_on <= on)
        .with_for_update(skip_locked=True)
    ).all()
    done = failed = 0
    for employee in due:
        try:
            with db.begin_nested():
                back = employee.returns_on
                if employee.status not in ENDED:
                    employee.returns_on = employee.returns_ordered_by = None
                    db.flush()
                    continue
                gone = db.scalars(
                    select(EmploymentPeriod).where(
                        EmploymentPeriod.tenant_id == tenant_id,
                        EmploymentPeriod.employee_id == employee.id,
                        EmploymentPeriod.closed_at.is_(None),
                        EmploymentPeriod.taken_back_at.is_(None),
                        EmploymentPeriod.ended_on < back - timedelta(days=1),
                    )
                ).all()
                for period in gone:
                    _close(db, period, employee)
                take_on(db, employee, back)
            done += 1
        except Exception:
            failed += 1
            _log.exception("Somebody could not be taken on again on their day")
    return Closed(done, failed)


def _end_suspensions(db: Session, period: EmploymentPeriod, employee: Employee) -> None:
    """A suspension of the employment that ends runs to its last day at most: it
    doesn't say "suspended" of whoever is taken on again."""
    last = period.ended_on
    #: still gone, not on the staff again: else a later suspension is of the new
    #: employment
    gone = employee.status in _STATUS_OF.values() and not _newer(db, period)
    ended = False
    for row in db.scalars(_holding(period.tenant_id, employee.id)).all():
        if row.from_day > last and not gone:
            continue
        _unhold(db, row, None)
        if row.until_day is not None and row.until_day <= last:
            continue
        if row.from_day <= last:
            row.until_day = last
        else:
            row.never_held = True
        row.lifted_on, row.lifted_by = day_of(db, period.tenant_id), period.ordered_by
        row.lifted_reason = "The employment ended."
        ended = True
    if ended:
        db.flush()
        sync_away(db, employee, day_of(db, period.tenant_id))


def _close(db: Session, period: EmploymentPeriod, employee: Employee) -> None:
    _end_suspensions(db, period, employee)
    for road in _roads():
        road.run(  # type: ignore[attr-defined]
            db, period.tenant_id, period.ordered_by, employee.party_id
        )
    period.closed_at = datetime.now(UTC)
    # after the sign-in has closed and never as a road: a mail server that is
    # down keeps nobody signed in
    tell_left(db, period.tenant_id, employee.id, period.ended_on)
    if (pictures := person_picture_road()) is not None:
        pictures.end(db, period.tenant_id, employee.party_id, period.ordered_by)
    # whoever is taken on again confirms where payslips go anew: the mailbox may
    # be somebody else's by then
    employee.payslip_address = employee.payslip_address_new = None
    employee.payslip_address_answered = None
    employee.payslip_address_since = None
    db.flush()
    _record(
        db,
        period.tenant_id,
        period.ordered_by,
        AUDIT_ACCESS_ENDED,
        "employment_period",
        period.id,
    )


@dataclass(frozen=True, slots=True)
class Closed:
    done: int
    failed: int


def follow_day(db: Session, *, tenant_id: UUID, on: date) -> int:
    """Leave that begins or ends without anybody doing anything, and names."""
    repair_names(db, tenant_id)
    staff = db.scalars(
        select(Employee)
        .where(
            Employee.tenant_id == tenant_id,
            Employee.status.in_(
                (
                    EmployeeStatus.ACTIVE,
                    EmployeeStatus.ON_LEAVE,
                    EmployeeStatus.SUSPENDED,
                )
            ),
        )
        .with_for_update(skip_locked=True)
    ).all()
    moved = 0
    for employee in staff:
        # Also picks up a suspension changed on the record's own page.
        if employee.status == EmployeeStatus.SUSPENDED or db.scalar(
            select(Suspension.id)
            .where(
                Suspension.tenant_id == tenant_id,
                Suspension.employee_id == employee.id,
            )
            .limit(1)
        ):
            sync_away(db, employee, on)
        stood_down = follow_suspension(db, employee, on)
        moved += stood_down | follow_leave(db, employee, on)
    return moved


def _newer(db: Session, period: EmploymentPeriod) -> bool:
    """A later employment of theirs has its own ending: only that one follows
    the person's record, and this one keeps its own day."""
    return (
        db.scalar(
            select(EmploymentPeriod.id)
            .where(
                EmploymentPeriod.tenant_id == period.tenant_id,
                EmploymentPeriod.employee_id == period.employee_id,
                EmploymentPeriod.taken_back_at.is_(None),
                EmploymentPeriod.started_on > period.started_on,
            )
            .limit(1)
        )
        is not None
    )


def close_due(db: Session, *, tenant_id: UUID, on: date) -> Closed:
    """End the access of everyone whose last day has passed. One that fails is
    tried again next time and never holds up the others. The day on the person's
    record is the one that counts: a period left behind follows it."""
    due = db.scalars(
        select(EmploymentPeriod)
        .join(
            Employee,
            (Employee.tenant_id == EmploymentPeriod.tenant_id)
            & (Employee.id == EmploymentPeriod.employee_id),
        )
        .where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.closed_at.is_(None),
            EmploymentPeriod.taken_back_at.is_(None),
            sa.or_(EmploymentPeriod.ended_on < on, Employee.date_of_leaving < on),
        )
        .with_for_update(skip_locked=True, of=EmploymentPeriod)
    ).all()
    done = failed = 0
    for period in due:
        try:
            with db.begin_nested():
                employee = _locked(db, tenant_id, period.employee_id)
                again = employee.status not in _STATUS_OF.values() or _newer(db, period)
                if again and _back_in_time(db, period, employee):
                    period.closed_at = datetime.now(UTC)  # taken on again
                else:
                    last = None if again else employee.date_of_leaving
                    if last is not None and last != period.ended_on:
                        period.ended_on = last
                        db.flush()
                    if period.ended_on >= on:
                        continue
                    _close(db, period, employee)
            done += 1
        except Exception:
            failed += 1
            _tell_stuck(db, tenant_id, period)
    return Closed(done, failed)


def _back_in_time(db: Session, period: EmploymentPeriod, employee: Employee) -> bool:
    """Taken on again with no day between: nothing is to close. With days between,
    the ending that was ordered still closes everything on its own day."""
    later = db.scalar(
        select(sa.func.min(EmploymentPeriod.started_on)).where(
            EmploymentPeriod.tenant_id == period.tenant_id,
            EmploymentPeriod.employee_id == period.employee_id,
            EmploymentPeriod.taken_back_at.is_(None),
            EmploymentPeriod.started_on > period.started_on,
        )
    )
    if later is None:
        if employee.status in _STATUS_OF.values():
            return False
        later = employee.date_of_joining
    return later <= period.ended_on + timedelta(days=1)


def _tell_stuck(db: Session, tenant_id: UUID, period: EmploymentPeriod) -> None:
    """What the roads say about a leaver whose access stayed open. A telling that
    fails never holds up the others, nor does a road that is not there."""
    try:
        roads = _roads()
    except Refused:
        _log.error("A leaver's access stays open: no road closes it")
        return
    for road in roads:
        stuck = road.stuck  # type: ignore[attr-defined]
        if stuck is None:
            continue
        try:
            with db.begin_nested():
                employee = _locked(db, tenant_id, period.employee_id)
                stuck(db, tenant_id, employee.party_id, period.id)
        except Exception:
            _log.exception("A leaver's stuck access could not be told")
