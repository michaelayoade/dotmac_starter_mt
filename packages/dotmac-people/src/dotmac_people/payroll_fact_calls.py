"""What only the staff records know of a person's pay period: the days and hours,
the leave that is paid and the numbers a statutory file names. The records stay
People's and are written here; whoever pays asks and gets shapes of People's own.
A refusal is ``work.Refused``, said to the person as it is."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import acting
from dotmac_kernel.display import company_zone
from dotmac_kernel.record_secrets import open_secret_of
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.models import Department, Employee
from dotmac_people.records import (
    AttendanceCorrection,
    AttendanceDay,
    Attended,
    Cause,
    CorrectionStatus,
    EmployeePrivate,
    EmploymentPeriod,
    EncashStatus,
    LeaveEncashment,
    LeaveMovement,
    LeaveRequest,
    LeaveStatus,
    LeaveType,
    RotaShift,
    Suspension,
)
from dotmac_people.settings import HOURS_COUNT


@dataclass(frozen=True, slots=True)
class StaffPaidDays:
    proration: Decimal
    note: str
    counted: int | None


@dataclass(frozen=True, slots=True)
class StaffMonthFacts:
    counted: int
    present: Decimal
    absent: Decimal
    unpaid: Decimal
    hours: Decimal
    reasons: str
    absent_part: Decimal


@dataclass(frozen=True, slots=True)
class StaffLeaveOwed:
    days: Decimal
    month_days: int
    note: str
    other_days: Decimal


def staff_last_days(
    db: Session, tenant_id: UUID
) -> list[tuple[UUID, date | None, bool]]:
    """Every staff record: the person, the last day once it is set, and whether
    the employment has ended."""
    rows = db.execute(
        select(Employee.party_id, Employee.date_of_leaving, Employee.status).where(
            Employee.tenant_id == tenant_id
        )
    ).all()
    return [(party, last, status in work.ENDED) for party, last, status in rows]


def _staff(db: Session, tenant_id: UUID, employee_ref: str) -> Any:
    try:
        return work.staff_of(db, tenant_id, UUID(employee_ref))
    except ValueError:
        return None


_NUMBERS = {
    "tax_number": "tax_secret_sealed",
    "pension_number": "pension_secret_sealed",
    "housing_number": "housing_secret_sealed",
}


def person_numbers(
    db: Session, tenant_id: UUID, employee_ref: str, wanted: frozenset[str]
) -> dict[str, str]:
    """Only the numbers asked for are opened."""
    employee = _staff(db, tenant_id, employee_ref)
    row = None
    if employee is not None:
        row = db.scalar(
            select(EmployeePrivate).where(
                EmployeePrivate.tenant_id == tenant_id,
                EmployeePrivate.employee_id == employee.id,
            )
        )
    said = {
        name: (open_secret_of(row, column) or "")
        if row is not None and getattr(row, column) is not None
        else ""
        for name, column in _NUMBERS.items()
        if name in wanted
    }
    if "staff_number" in wanted:
        said["staff_number"] = "" if employee is None else employee.employee_code
    if "department" in wanted:
        department = (
            None
            if employee is None or employee.department_id is None
            else db.get(Department, employee.department_id)
        )
        said["department"] = "" if department is None else department.name
    return said


def numbers_missing(
    db: Session, tenant_id: UUID, refs: frozenset[str], wanted: frozenset[str]
) -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """Whether each number is there; none is opened."""
    columns = {
        "tax_number": "tax_secret_sealed",
        "pension_number": "pension_secret_sealed",
    }
    out: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for ref in refs:
        employee = _staff(db, tenant_id, ref)
        if employee is None:
            continue
        row = db.scalar(
            select(EmployeePrivate).where(
                EmployeePrivate.tenant_id == tenant_id,
                EmployeePrivate.employee_id == employee.id,
            )
        )
        lacking = tuple(
            name
            for name in sorted(wanted)
            if name in columns and (row is None or getattr(row, columns[name]) is None)
        )
        if lacking:
            out[ref] = (
                ("employee", str(employee.id), lacking)
                if row is None
                else ("employee_private", str(row.id), lacking)
            )
    return out


_CHANGED = {
    "tax_number": "tax_changed",
    "pension_number": "pension_changed",
    "housing_number": "housing_changed",
}


def numbers_changed(
    db: Session, tenant_id: UUID, refs: frozenset[str]
) -> dict[str, tuple[str, str, tuple[tuple[str, datetime], ...]]]:
    """When each number was last written; none is opened."""
    out: dict[str, tuple[str, str, tuple[tuple[str, datetime], ...]]] = {}
    for ref in refs:
        employee = _staff(db, tenant_id, ref)
        if employee is None:
            continue
        row = db.scalar(
            select(EmployeePrivate).where(
                EmployeePrivate.tenant_id == tenant_id,
                EmployeePrivate.employee_id == employee.id,
            )
        )
        if row is None:
            continue
        numbers = tuple(
            (name, getattr(row, column))
            for name, column in _CHANGED.items()
            if getattr(row, column) is not None
        )
        if numbers:
            out[ref] = ("employee_private", str(row.id), numbers)
    return out


def left(db: Session, tenant_id: UUID) -> dict[str, date]:
    """Everybody whose employment has ended, with the last day."""
    rows = db.execute(
        select(Employee.party_id, Employee.date_of_leaving).where(
            Employee.tenant_id == tenant_id,
            Employee.date_of_leaving <= work.day_of(db, tenant_id),
        )
    )
    return {str(party): day for party, day in rows}


def leaving(db: Session, tenant_id: UUID, employee_ref: str) -> date | None:
    """The last day, once it is set, to come or gone."""
    employee = _staff(db, tenant_id, employee_ref)
    return None if employee is None else employee.date_of_leaving


def _span(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def paid_days(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    *,
    working: bool,
) -> StaffPaidDays:
    """``working``: the company pays by working days."""
    try:
        party = UUID(employee_ref)
    except ValueError:
        raise work.Refused("This person is not on the staff.") from None
    employee = work.staff_of(db, tenant_id, party)
    if employee is None or employee.status == "DRAFT":
        raise work.Refused("This person is not on the staff.")
    counted = set(
        work.working_days(db, tenant_id, first, last) if working else _span(first, last)
    )
    if not counted:
        raise work.Refused("The period has no day to count.")
    windows = [
        (row.started_on, row.ended_on)
        for row in db.scalars(
            select(EmploymentPeriod).where(
                EmploymentPeriod.tenant_id == tenant_id,
                EmploymentPeriod.employee_id == employee.id,
                EmploymentPeriod.taken_back_at.is_(None),
            )
        )
    ]
    ends = employee.date_of_leaving or last
    windows.append((employee.date_of_joining, ends))
    employed = {d for d in counted if any(a <= d <= b for a, b in windows)}
    if not employed:
        raise work.Refused("Not employed on any day of the period.")
    leave = db.execute(
        select(LeaveRequest)
        .join(
            LeaveType,
            (LeaveType.tenant_id == LeaveRequest.tenant_id)
            & (LeaveType.id == LeaveRequest.leave_type_id),
        )
        .where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status == LeaveStatus.APPROVED,
            LeaveType.unpaid.is_(True),
            LeaveRequest.from_day <= last,
            LeaveRequest.until_day >= first,
        )
        .order_by(LeaveRequest.from_day, LeaveRequest.id)
    ).scalars()
    #: The part of each day that is not paid; two reasons never count twice.
    off: dict[date, Decimal] = {}
    records = []
    for row in leave:
        days = [d for d in _span(row.from_day, row.until_day) if d in employed]
        if not days:
            continue
        for one in days:
            off[one] = max(
                off.get(one, Decimal(0)), Decimal("0.5" if row.half_day else 1)
            )
        records.append(f"leave {str(row.id)[:8]}")
    # in one order every time: the note's words are compared when a run is approved
    for held in db.scalars(
        select(Suspension)
        .where(
            Suspension.tenant_id == tenant_id,
            Suspension.employee_id == employee.id,
            Suspension.with_pay.is_(False),
            Suspension.never_held.is_(False),
            Suspension.from_day <= last,
        )
        .order_by(Suspension.from_day, Suspension.id)
    ):
        days = [
            d
            for d in _span(max(held.from_day, first), min(held.until_day or last, last))
            if d in employed
        ]
        if not days:
            continue
        off.update({one: Decimal(1) for one in days})
        records.append(f"suspension {str(held.id)[:8]}")
    unpaid = sum(off.values(), Decimal(0))
    paid = max(Decimal(len(employed)) - unpaid, Decimal(0))
    basis = "working" if working else "calendar"
    note = f"{len(counted)} {basis} days; employed {len(employed)}"
    if records:
        note += f"; unpaid {unpaid} ({', '.join(records)})"
    return StaffPaidDays(paid / len(counted), note, counted=len(counted))


def pay_changes(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    since: datetime,
) -> tuple[tuple[str, UUID, str], ...]:
    """What was decided since ``since`` that touches these days, by kind and
    id. A holiday or a shift plan is not named: it is never paid by itself."""
    try:
        employee = work.staff_of(db, tenant_id, UUID(employee_ref))
    except ValueError:
        return ()
    if employee is None:
        return ()
    named: list[tuple[str, UUID, str]] = []
    for row in db.scalars(
        select(LeaveRequest)
        .join(
            LeaveType,
            (LeaveType.tenant_id == LeaveRequest.tenant_id)
            & (LeaveType.id == LeaveRequest.leave_type_id),
        )
        .where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status.in_((LeaveStatus.APPROVED, LeaveStatus.CANCELLED)),
            LeaveType.unpaid.is_(True),
            LeaveRequest.from_day <= last,
            LeaveRequest.until_day >= first,
            LeaveRequest.updated_at > since,
        )
    ):
        said = "cancelled" if row.status == LeaveStatus.CANCELLED else "approved"
        named.append(("leave", row.id, f"unpaid leave from {row.from_day} {said}"))
    for held in db.scalars(
        select(Suspension).where(
            Suspension.tenant_id == tenant_id,
            Suspension.employee_id == employee.id,
            Suspension.from_day <= last,
            (Suspension.until_day.is_(None)) | (Suspension.until_day >= first),
            Suspension.updated_at > since,
        )
    ):
        named.append(("suspension", held.id, f"suspension from {held.from_day}"))
    for period in db.scalars(
        select(EmploymentPeriod).where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.employee_id == employee.id,
            EmploymentPeriod.ended_on >= first,
            EmploymentPeriod.started_on <= last,
            EmploymentPeriod.updated_at > since,
        )
    ):
        named.append(("employment", period.id, f"employment ended {period.ended_on}"))
    for noted in db.scalars(
        select(AttendanceCorrection).where(
            AttendanceCorrection.tenant_id == tenant_id,
            AttendanceCorrection.employee_id == employee.id,
            AttendanceCorrection.status == CorrectionStatus.APPROVED,
            AttendanceCorrection.from_day <= last,
            AttendanceCorrection.until_day >= first,
            AttendanceCorrection.decided_at > since,
        )
    ):
        named.append(
            ("attendance", noted.id, f"attendance from {noted.from_day} corrected")
        )
    return tuple(named)


def month_facts(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    *,
    working_days_pay: bool,
) -> StaffMonthFacts:
    """The days and hours of a period as they are noted. Writes nothing."""
    days = paid_days(db, tenant_id, employee_ref, first, last, working=working_days_pay)
    employee = _staff(db, tenant_id, employee_ref)
    working = work.working_days(db, tenant_id, first, last)
    noted = {
        row.on_day: row
        for row in db.scalars(
            select(AttendanceDay).where(
                AttendanceDay.tenant_id == tenant_id,
                AttendanceDay.employee_id == employee.id,
                AttendanceDay.on_day >= first,
                AttendanceDay.on_day <= last,
            )
        )
    }
    present = sum(
        (
            Decimal("0.5") if row.status == Attended.HALF_DAY else Decimal(1)
            for row in noted.values()
            if row.status in (Attended.PRESENT, Attended.FROM_HOME, Attended.HALF_DAY)
        ),
        Decimal(0),
    )
    # Leave and suspension already say what those days pay: never absent too.
    away = _away(db, tenant_id, employee.id, first, last)
    employed = _employed(db, tenant_id, employee, first, last)
    absent = sorted(
        d
        for d, row in noted.items()
        if row.status == Attended.ABSENT
        and d in working
        and d in employed
        and d not in away
    )
    measure = len(working) if working_days_pay else len(_span(first, last))
    reasons = [days.note]
    if not noted:
        reasons.append("Nothing noted this month")
    if absent:
        reasons.append("absent " + ", ".join(f"{d:%d %b}" for d in absent))
    open_days = sorted(
        d for d, row in noted.items() if row.came_at and row.left_at is None
    )
    if open_days:
        reasons.append("no check-out " + ", ".join(f"{d:%d %b}" for d in open_days))
    off_duty = {d for d, row in noted.items() if row.status == Attended.ABSENT}
    # a published shift on a whole day of leave or suspension is not worked
    off_duty |= _away(db, tenant_id, employee.id, first, last, whole=True)
    hours = _hours(db, tenant_id, employee.id, noted, off_duty, first, last)
    unpaid = Decimal(len(working)) * (1 - days.proration)
    return StaffMonthFacts(
        counted=len(working),
        present=present,
        absent=Decimal(len(absent)),
        unpaid=unpaid.quantize(Decimal("0.01")),
        hours=hours,
        reasons="; ".join(reasons),
        absent_part=Decimal(len(absent)) / measure if measure else Decimal(0),
    )


def _away(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    first: date,
    last: date,
    *,
    whole: bool = False,
) -> set[date]:
    """Days of approved leave of any kind, or of a suspension. ``whole``: not
    the half days."""
    spans = [
        (row.from_day, row.until_day)
        for row in db.scalars(
            select(LeaveRequest).where(
                LeaveRequest.tenant_id == tenant_id,
                LeaveRequest.employee_id == employee_id,
                LeaveRequest.status == LeaveStatus.APPROVED,
                LeaveRequest.from_day <= last,
                LeaveRequest.until_day >= first,
            )
        )
        if not (whole and row.half_day)
    ] + [
        (row.from_day, row.until_day or last)
        for row in db.scalars(
            select(Suspension).where(
                Suspension.tenant_id == tenant_id,
                Suspension.employee_id == employee_id,
                Suspension.never_held.is_(False),
                Suspension.from_day <= last,
            )
        )
    ]
    return {d for a, b in spans for d in _span(max(a, first), min(b, last))}


def _employed(
    db: Session, tenant_id: UUID, employee: Any, first: date, last: date
) -> set[date]:
    windows = [
        (row.started_on, row.ended_on)
        for row in db.scalars(
            select(EmploymentPeriod).where(
                EmploymentPeriod.tenant_id == tenant_id,
                EmploymentPeriod.employee_id == employee.id,
                EmploymentPeriod.taken_back_at.is_(None),
            )
        )
    ]
    windows.append((employee.date_of_joining, employee.date_of_leaving or last))
    return {d for d in _span(first, last) if any(a <= d <= b for a, b in windows)}


def _hours(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    noted: dict[date, Any],
    off_duty: set[date],
    first: date,
    last: date,
) -> Decimal:
    """By the company's choice: checked in to checked out, the published
    shifts, or what of the first falls inside the second."""
    how = str(resolve(db, HOURS_COUNT, tenant_id=tenant_id))
    came = [
        (row.came_at, row.left_at)
        for row in noted.values()
        if row.came_at is not None and row.left_at is not None
    ]
    shifts: list[tuple[datetime, datetime]] = []
    zone = company_zone(db, tenant_id)
    if how != "attended":
        shifts = [
            (row.starts_at, row.ends_at)
            for row in db.scalars(
                select(RotaShift).where(
                    RotaShift.tenant_id == tenant_id,
                    RotaShift.employee_id == employee_id,
                    RotaShift.status == "published",
                    # one day more each way: the day of checking in decides the
                    # month of a shift at its edge, so nothing counts twice
                    RotaShift.starts_at
                    >= datetime.combine(first - timedelta(days=1), time(), zone),
                    RotaShift.starts_at
                    < datetime.combine(last + timedelta(days=2), time(), zone),
                )
            )
        ]
    if how == "planned":
        spans = [
            (a, b)
            for a, b in shifts
            if first <= a.astimezone(zone).date() <= last
            and a.astimezone(zone).date() not in off_duty
        ]
    elif how == "attended":
        spans = came
    else:
        spans = [
            (max(a, c), min(b, d))
            for a, b in came
            for c, d in shifts
            if max(a, c) < min(b, d)
        ]
    seconds = sum((b - a).total_seconds() for a, b in spans)
    return (Decimal(int(seconds)) / 3600).quantize(Decimal("0.01"))


def _leaver(db: Session, tenant_id: UUID, employee_ref: str) -> Any:
    employee = _staff(db, tenant_id, employee_ref)
    if employee is None or employee.date_of_leaving is None:
        raise work.Refused("This person's employment has not been ended.")
    return employee


def _unused(
    db: Session, tenant_id: UUID, employee: Any, paid: bool = True
) -> dict[UUID, Decimal]:
    """Balances of the kinds that are (or are not) paid on leaving, in the last
    day's year."""
    last = employee.date_of_leaving
    if db.scalar(
        select(LeaveRequest.id)
        .where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.employee_id == employee.id,
            LeaveRequest.status == LeaveStatus.APPROVED,
            LeaveRequest.until_day > last,
        )
        .limit(1)
    ):
        raise work.Refused("Cancel the leave approved after the last day.")
    kinds = db.scalars(
        select(LeaveType).where(
            LeaveType.tenant_id == tenant_id,
            LeaveType.paid_on_leaving.is_(paid),
            LeaveType.unpaid.is_(False),
        )
    )
    found = {
        kind.id: work.balance(db, tenant_id, employee.id, kind.id, last.year)
        for kind in kinds
    }
    return {key: days for key, days in found.items() if days > 0}


def leave_owed(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    by_calendar_days: bool,
) -> StaffLeaveOwed:
    employee = _leaver(db, tenant_id, employee_ref)
    if not first <= employee.date_of_leaving <= last:
        raise work.Refused("The last day is not in this period.")
    month = (
        _span(first, last)
        if by_calendar_days
        else work.working_days(db, tenant_id, first, last)
    )
    if not month:
        raise work.Refused("The month has no day to count.")
    days = sum(_unused(db, tenant_id, employee).values(), Decimal(0))
    basis = "calendar days" if by_calendar_days else "working days"
    other = sum(_unused(db, tenant_id, employee, False).values(), Decimal(0))
    return StaffLeaveOwed(days, len(month), basis, other)


def _movement(
    tenant_id: UUID, employee: Any, kind: UUID, year: int, **said: Any
) -> LeaveMovement:
    return LeaveMovement(
        tenant_id=tenant_id,
        employee_id=employee.id,
        leave_type_id=kind,
        year=year,
        **said,
    )


def leave_paid(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    payslip_id: UUID,
    days: Decimal,
) -> None:
    employee = _leaver(db, tenant_id, employee_ref)
    db.refresh(employee, with_for_update=True)
    owed = _unused(db, tenant_id, employee)
    if sum(owed.values(), Decimal(0)) != days:
        raise work.Refused(
            "Leave changed since the run was proposed: cancel and propose again."
        )
    for kind, unused in owed.items():
        db.add(
            _movement(
                tenant_id,
                employee,
                kind,
                employee.date_of_leaving.year,
                days=-unused,
                cause=Cause.PAID,
                request_id=uuid5(payslip_id, str(kind)),
                made_by=actor,
            )
        )
    db.flush()


def _approved(db: Session, tenant_id: UUID, employee_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(LeaveEncashment)
            .where(
                LeaveEncashment.tenant_id == tenant_id,
                LeaveEncashment.employee_id == employee_id,
                LeaveEncashment.status == EncashStatus.APPROVED,
            )
            .order_by(LeaveEncashment.id)
        )
    )


def encash_owed(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    by_calendar_days: bool,
) -> StaffLeaveOwed:
    """Approved and not yet paid, with the days a day's pay is divided by."""
    employee = _staff(db, tenant_id, employee_ref)
    rows = _approved(db, tenant_id, employee.id) if employee else []
    days = sum((r.days for r in rows), Decimal(0))
    month = (
        _span(first, last)
        if by_calendar_days
        else work.working_days(db, tenant_id, first, last)
    )
    if days and not month:
        raise work.Refused("The month has no day to count.")
    basis = "calendar days" if by_calendar_days else "working days"
    return StaffLeaveOwed(days, len(month), basis, Decimal(0))


def _moving(db: Session, step: str) -> AbstractContextManager[None]:
    """The declared step of a leave payout: only inside a command, which a pay
    run's posting and a payslip's reversal are."""
    # here, not at the top: the manifest stands on this package's files
    from dotmac_people.manifest import module

    return acting(db, module, LeaveEncashment, step)


def encash_paid(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    payslip_id: UUID,
    days: Decimal,
) -> None:
    """Under the person's lock: what is approved now is what the run proposed,
    so a request is paid by one payslip only."""
    employee = _staff(db, tenant_id, employee_ref)
    if employee is None:
        raise work.Refused("This person is not on the staff.")
    db.refresh(employee, with_for_update=True)
    rows = _approved(db, tenant_id, employee.id)
    if sum((r.days for r in rows), Decimal(0)) != days:
        raise work.Refused(
            "Leave changed since the run was proposed: cancel and propose again."
        )
    with _moving(db, "mark_paid"):
        for row in rows:
            row.status, row.payslip_id = EncashStatus.PAID, payslip_id
    db.flush()


def encash_returned(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    payslip_id: UUID,
) -> None:
    """The payslip was reversed: approved again, the days still set aside."""
    paid = db.scalars(
        select(LeaveEncashment)
        .where(
            LeaveEncashment.tenant_id == tenant_id,
            LeaveEncashment.payslip_id == payslip_id,
            LeaveEncashment.status == EncashStatus.PAID,
        )
        .with_for_update()
    ).all()
    if paid:
        with _moving(db, "take_back_paid"):
            for row in paid:
                row.status, row.payslip_id = EncashStatus.APPROVED, None
    db.flush()


def leave_returned(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_ref: str,
    payslip_id: UUID,
) -> None:
    employee = _staff(db, tenant_id, employee_ref)
    if employee is None:
        raise work.Refused("This person is not on the staff.")
    kinds = db.scalars(select(LeaveType.id).where(LeaveType.tenant_id == tenant_id))
    ours = [uuid5(payslip_id, str(kind)) for kind in kinds]
    for row in db.scalars(
        select(LeaveMovement).where(
            LeaveMovement.tenant_id == tenant_id,
            LeaveMovement.employee_id == employee.id,
            LeaveMovement.cause == Cause.PAID,
            LeaveMovement.request_id.in_(ours),
        )
    ).all():
        db.add(
            _movement(
                tenant_id,
                employee,
                row.leave_type_id,
                row.year,
                days=-row.days,
                cause=Cause.CORRECTION,
                request_id=row.request_id,
                made_by=actor,
            )
        )
    db.flush()


#: Everything People hands to whoever pays. None of it asks a right: who calls
#: keeps the right of its own page, file or point.
payroll_facts: Final = SimpleNamespace(
    person_numbers=person_numbers,
    numbers_missing=numbers_missing,
    numbers_changed=numbers_changed,
    left=left,
    leaving=leaving,
    last_days=staff_last_days,
    paid_days=paid_days,
    pay_changes=pay_changes,
    month_facts=month_facts,
    leave_owed=leave_owed,
    leave_paid=leave_paid,
    leave_returned=leave_returned,
    encash_owed=encash_owed,
    encash_paid=encash_paid,
    encash_returned=encash_returned,
)
