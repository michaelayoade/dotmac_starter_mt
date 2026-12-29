"""Approve, refuse and cancel: the steps of a leave request. Who may is judged
when the button is offered and again once the employee's row is locked, so two
decisions can't spend the same days."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_people import work
from dotmac_people.falls import tell_planner
from dotmac_people.models import Employee
from dotmac_people.own_work import note_own, second_person
from dotmac_people.records import Cause, LeaveRequest, LeaveStatus, LeaveType
from dotmac_people.staff_standing import follow_standing

DECIDE = "people.leave.decide"


def _holds(db: Session, tenant_id: UUID, actor: UUID, code: str) -> bool:
    tenant, party = db.get(Tenant, tenant_id), db.get(Party, actor)
    if tenant is None or party is None:
        return False
    return authorize_party(db, tenant=tenant, party=party, code=code)


def _session(row: LeaveRequest) -> Session:
    db = object_session(row)
    assert db is not None
    return db


def _employee(db: Session, row: LeaveRequest) -> Employee:
    found = db.get(Employee, row.employee_id)
    assert found is not None and found.tenant_id == row.tenant_id
    return found


def _not_to_decide(locked: Any, row: LeaveRequest) -> str | None:
    """Nobody decides their own. The manager asked, or a holder of the right to
    decide for anyone."""
    db, actor = _session(row), UUID(locked.actor_id)
    if _employee(db, row).party_id == actor and second_person(db, row.tenant_id):
        return "Somebody else decides this."
    if row.asked_party_id != actor and not _holds(db, row.tenant_id, actor, DECIDE):
        return "This is not yours to decide."
    return None


def _not_to_approve(locked: Any, row: LeaveRequest) -> str | None:
    if why := _not_to_decide(locked, row):
        return why
    db = _session(row)
    if not work.works_here(_employee(db, row), row.until_day):
        return "The employment does not cover these dates."
    kind = db.get(LeaveType, row.leave_type_id)
    assert kind is not None
    left = work.balance(
        db, row.tenant_id, row.employee_id, row.leave_type_id, row.from_day.year
    )
    if not kind.unpaid and row.days > left:
        return "Not enough days are left."
    return None


def _not_to_cancel(locked: Any, row: LeaveRequest) -> str | None:
    """By the person, or by somebody who decides for anyone. Leave of one's own
    that has begun is for somebody else."""
    db, actor = _session(row), UUID(locked.actor_id)
    if _employee(db, row).party_id != actor:
        if not _holds(db, row.tenant_id, actor, DECIDE):
            return "This is not yours to cancel."
    elif row.status == LeaveStatus.APPROVED and row.from_day <= work.day_of(
        object_session(row), row.tenant_id
    ):
        return "Leave that has begun is cancelled by HR."
    return None


def _again(check: Any, locked: Any, row: LeaveRequest) -> Employee:
    """Lock the employee, then judge once more on what is true now. Locked here,
    not by the road: it orders only the tables a module names a lock order for,
    and people names none."""
    db = _session(row)
    employee = work._locked(db, row.tenant_id, row.employee_id)
    if why := check(locked, row):
        raise ConflictError(why, code="blocked")
    return employee


def _decided(locked: Any, row: LeaveRequest, status: LeaveStatus) -> None:
    db = _session(row)
    if _employee(db, row).party_id == UUID(locked.actor_id):
        note_own(db, row.tenant_id, UUID(locked.actor_id), "leave_request", row.id)
    row.status = status
    row.decided_by, row.decided_at = UUID(locked.actor_id), datetime.now(UTC)
    _session(row).flush()


def _approve(locked: Any, row: LeaveRequest, value: Act, now: datetime) -> list[Any]:
    employee = _again(_not_to_approve, locked, row)
    db = _session(row)
    work._move(db, row, Cause.TAKEN, -row.days, UUID(locked.actor_id))
    _decided(locked, row, LeaveStatus.APPROVED)
    work.follow_leave(db, employee, work.day_of(db, row.tenant_id))
    follow_standing(db, row.tenant_id, work.day_of(db, row.tenant_id), employee.id)
    work._tell(db, row, employee, away=True)
    work._tell_decided(db, row, employee)
    tell_planner(db, employee, row.from_day, row.until_day, f"leave:{row.id}")
    work.pay_told(db, employee, row.from_day, row.until_day, f"approved:{row.id}")
    return []


def _refuse(locked: Any, row: LeaveRequest, value: Act, now: datetime) -> list[Any]:
    if not value.reason.strip():
        raise ConflictError("Say why it is refused.", code="blocked")
    employee = _again(_not_to_decide, locked, row)
    row.refusal = value.reason.strip()[:400]
    _decided(locked, row, LeaveStatus.REFUSED)
    work._tell_decided(_session(row), row, employee)
    return []


def _cancel(locked: Any, row: LeaveRequest, value: Act, now: datetime) -> list[Any]:
    employee = _again(_not_to_cancel, locked, row)
    db = _session(row)
    was_approved = row.status == LeaveStatus.APPROVED
    if was_approved:
        work._move(db, row, Cause.RETURNED, row.days, UUID(locked.actor_id))
    row.status = LeaveStatus.CANCELLED
    db.flush()
    if was_approved:
        work.follow_leave(db, employee, work.day_of(db, row.tenant_id))
        today_here = work.day_of(db, row.tenant_id)
        follow_standing(db, row.tenant_id, today_here, employee.id)
        work._tell(db, row, employee, away=False)
        key = f"cancelled:{row.id}"
        work.pay_told(db, employee, row.from_day, row.until_day, key)
    return []


STEPS: dict[str, Step] = {
    "approve": Step(blocked=_not_to_approve, rule=_approve),
    "refuse": Step(blocked=_not_to_decide, rule=_refuse),
    "cancel": Step(blocked=_not_to_cancel, rule=_cancel),
}


def asked_of_me(viewer: Any) -> Any:
    """Without the right to decide for anyone, a person sees what is asked of
    them."""
    return LeaveRequest.asked_party_id == viewer.person_id


def own_leave(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    """A person's own requests, where somebody else decides them."""
    if not second_person(db, tenant_id):
        return sa.false()
    return LeaveRequest.employee_id.in_(
        select(Employee.id).where(
            Employee.tenant_id == tenant_id, Employee.party_id == person_id
        )
    )


def reason_lines(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Why they asked: for the person, the one asked and whoever decides for
    anyone. To everybody else who may open the request there is no reason."""
    if offset:
        return []
    row = ctx.db.get(LeaveRequest, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id or not row.reason:
        return []
    employee, actor = _employee(ctx.db, row), UUID(ctx.actor_id)
    if actor not in (employee.party_id, row.asked_party_id) and not _holds(
        ctx.db, ctx.tenant_id, actor, DECIDE
    ):
        return []
    return [Entry(str(row.id), row.created_at, employee.employee_name, row.reason)]


REASON: Final = EntriesSection(
    "reason", LocalizedText("people.section.leave_reason", "Reason"), reason_lines
)


__all__ = ["DECIDE", "REASON", "STEPS", "asked_of_me", "own_leave"]
