"""Paying unused leave while still employed: HR asks, somebody with the right
approves, and approval takes the days out of the balance so that they can't
also be taken. Payroll pays what is approved and nothing else."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Step
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session, object_session

from dotmac_people import work
from dotmac_people.models import Employee
from dotmac_people.own_work import note_own, second_person
from dotmac_people.records import (
    Cause,
    EncashStatus,
    LeaveEncashment,
    LeaveMovement,
    LeaveType,
)
from dotmac_people.settings import ENCASH_DAYS_A_YEAR, ENCASH_DAYS_KEPT


def _refused(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _paid_kind(db: Session, tenant_id: UUID, leave_type_id: Any) -> None:
    kind = db.get(LeaveType, leave_type_id)
    if (
        kind is None
        or kind.tenant_id != tenant_id
        or not kind.active
        or kind.unpaid
        or not kind.paid_while_employed
    ):
        raise _refused("This kind of leave is not paid while employed.")


def ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    employee = ctx.db.get(Employee, UUID(str(values["employee_id"])))
    if (
        employee is None
        or employee.tenant_id != ctx.tenant_id
        # on purpose the status (D-1725): no cash-out is asked during notice
        or employee.status in work.ENDED
    ):
        raise _refused("They are not on the staff.")
    _paid_kind(ctx.db, ctx.tenant_id, UUID(str(values["leave_type_id"])))
    days = Decimal(str(values["days"]))
    if not days.is_finite() or not 0 < days <= 366:
        raise _refused("Say how many days.")
    ctx.db.add(
        LeaveEncashment(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=EncashStatus.ASKED,
            **values,
        )
    )
    ctx.db.flush()
    return record_id


def approved_in(db: Session, tenant_id: UUID, employee_id: UUID, year: int) -> Decimal:
    """Days of the year already approved or paid, over every kind."""
    total = db.scalar(
        sa.select(sa.func.sum(LeaveEncashment.days)).where(
            LeaveEncashment.tenant_id == tenant_id,
            LeaveEncashment.employee_id == employee_id,
            LeaveEncashment.year == year,
            LeaveEncashment.status.in_((EncashStatus.APPROVED, EncashStatus.PAID)),
        )
    )
    return Decimal(total or 0)


def over_limit(
    days: Decimal, left: Decimal, already: Decimal, most: int, kept: int
) -> str:
    """Why the company's numbers don't allow it; empty when they do."""
    if already + days > most:
        return f"At most {most} days a year are paid this way."
    if left - days < kept:
        return f"Not enough days are left: {kept} must remain."
    return ""


def _movement(row: LeaveEncashment, cause: Cause, days: Decimal, actor: UUID) -> Any:
    return LeaveMovement(
        tenant_id=row.tenant_id,
        employee_id=row.employee_id,
        leave_type_id=row.leave_type_id,
        year=row.year,
        days=days,
        cause=cause,
        request_id=row.id,
        made_by=actor,
    )


def _not_their_own(locked: Any, row: LeaveEncashment) -> str | None:
    db = object_session(row)
    assert db is not None
    employee = db.get(Employee, row.employee_id)
    assert employee is not None
    if employee.party_id == UUID(locked.actor_id) and second_person(db, row.tenant_id):
        return "Somebody else decides this."
    return None


def _taken(row: LeaveEncashment) -> tuple[Session, Employee]:
    """The person's row locked, then this one read again: two presses can't
    spend the same days."""
    db = object_session(row)
    assert db is not None
    employee = work._locked(db, row.tenant_id, row.employee_id)
    db.refresh(row)
    return db, employee


def _decided(
    db: Session, row: LeaveEncashment, employee: Employee, actor: UUID, to: EncashStatus
) -> None:
    if employee.party_id == actor:
        note_own(db, row.tenant_id, actor, "leave_encashment", row.id)
    row.status = to
    row.decided_by, row.decided_at = actor, datetime.now(UTC)
    db.flush()


def _approve(locked: Any, row: LeaveEncashment, value: Any, now: Any) -> tuple[()]:
    db, employee = _taken(row)
    actor = UUID(locked.actor_id)
    if row.status != EncashStatus.ASKED:
        raise _refused("It is decided already.")
    if why := _not_their_own(locked, row):
        raise _refused(why)
    _paid_kind(db, row.tenant_id, row.leave_type_id)
    # on purpose also during notice: leave days are settled with the leaving
    # (D-1725); don't change to the last-day rule
    if employee.status in work.ENDED or employee.date_of_leaving is not None:
        raise _refused("They are leaving: the final pay covers unused days.")
    if why := over_limit(
        row.days,
        work.balance(db, row.tenant_id, employee.id, row.leave_type_id, row.year),
        approved_in(db, row.tenant_id, employee.id, row.year),
        int(resolve(db, ENCASH_DAYS_A_YEAR, tenant_id=row.tenant_id)),
        int(resolve(db, ENCASH_DAYS_KEPT, tenant_id=row.tenant_id)),
    ):
        raise _refused(why)
    db.add(_movement(row, Cause.PAID, -row.days, actor))
    _decided(db, row, employee, actor, EncashStatus.APPROVED)
    return ()


def _refuse(locked: Any, row: LeaveEncashment, value: Any, now: Any) -> tuple[()]:
    db, employee = _taken(row)
    if row.status != EncashStatus.ASKED:
        raise _refused("It is decided already.")
    if why := _not_their_own(locked, row):
        raise _refused(why)
    _decided(db, row, employee, UUID(locked.actor_id), EncashStatus.REFUSED)
    return ()


def _cancel(locked: Any, row: LeaveEncashment, value: Any, now: Any) -> tuple[()]:
    db, _ = _taken(row)
    if row.status not in (EncashStatus.ASKED, EncashStatus.APPROVED):
        raise _refused("It is paid or closed already.")
    if row.status == EncashStatus.APPROVED:
        db.add(_movement(row, Cause.RETURNED, row.days, UUID(locked.actor_id)))
    row.status = EncashStatus.CANCELLED
    db.flush()
    return ()


STEPS: dict[str, Step] = {
    "approve": Step(blocked=_not_their_own, rule=_approve),
    "refuse": Step(blocked=_not_their_own, rule=_refuse),
    "cancel": Step(rule=_cancel),
}

__all__ = ["STEPS", "approved_in", "ask", "over_limit"]
