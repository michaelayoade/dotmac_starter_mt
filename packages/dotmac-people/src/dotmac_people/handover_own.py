"""The staff directory's own things to hand over: leave they were asked to
decide, and their post where people report to it."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_people import service, work
from dotmac_people.contracts import (
    AssignmentType,
    PeopleError,
    PositionAssignmentCommand,
)
from dotmac_people.handover import (
    NO_DAY,
    NO_POST,
    OWN_LEAVE,
    HandoverSource,
)
from dotmac_people.models import Employee, Position, PositionAssignment
from dotmac_people.own_work import second_person
from dotmac_people.records import LeaveRequest, LeaveStatus, LeavingNotice

_GONE = T("people.handover.gone", "This is not theirs any more")


def _notice_day(db: Session, tenant_id: UUID, employee_id: UUID) -> date | None:
    """The last day of a standing notice."""
    return db.scalar(
        select(LeavingNotice.last_day).where(
            LeavingNotice.tenant_id == tenant_id,
            LeavingNotice.employee_id == employee_id,
            LeavingNotice.withdrawn_on.is_(None),
            LeavingNotice.taken_on.is_(None),
        )
    )


def _leave_items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    rows = db.execute(
        select(LeaveRequest, Party.display_name)
        .join(Employee, Employee.id == LeaveRequest.employee_id)
        .join(Party, Party.id == Employee.party_id)
        .where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.asked_party_id == person,
            LeaveRequest.status == LeaveStatus.SUBMITTED,
        )
        .order_by(LeaveRequest.from_day)
    ).all()
    return [
        (str(row.id), f"Leave of {name}, {row.from_day} to {row.until_day}")
        for row, name in rows
    ]


def _give_leave(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    row = ctx.db.get(LeaveRequest, UUID(key), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or row.asked_party_id != holder:
        raise ActionRefused(_GONE)
    asking = ctx.db.get(Employee, row.employee_id)
    own = asking is not None and asking.party_id == to
    if own and second_person(ctx.db, ctx.tenant_id):
        raise ActionRefused(OWN_LEAVE)
    row.asked_party_id = to
    ctx.db.flush()


def _still(column: object, day: date) -> object:
    return or_(column.is_(None), column >= day)  # type: ignore[attr-defined]


def _post_items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    """Posts they hold that others report to, and nobody stands in for yet."""
    held = db.execute(
        select(PositionAssignment, Position)
        .join(Position, Position.id == PositionAssignment.position_id)
        .join(Employee, Employee.id == PositionAssignment.employee_id)
        .where(
            PositionAssignment.tenant_id == tenant_id,
            Employee.party_id == person,
            _still(PositionAssignment.end_date, work.day_of(db, tenant_id)),
        )
    ).all()
    found = []
    for assignment, position in held:
        below = db.scalar(
            select(Position.id)
            .where(
                Position.tenant_id == tenant_id,
                Position.parent_id == position.id,
                Position.is_active.is_(True),
            )
            .limit(1)
        )
        other = db.scalar(
            select(PositionAssignment.id)
            .where(
                PositionAssignment.tenant_id == tenant_id,
                PositionAssignment.position_id == position.id,
                PositionAssignment.employee_id != assignment.employee_id,
                _still(PositionAssignment.end_date, work.day_of(db, tenant_id)),
            )
            .limit(1)
        )
        if below is not None and other is None:
            found.append(
                (str(assignment.id), f"Post {position.name}: people report to it")
            )
    return found


def _give_post(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    """The new person acts in the post from the day after the last day, when
    the leaver's holding ends; nothing changes before that."""
    held = ctx.db.get(PositionAssignment, UUID(key), with_for_update=True)
    leaver = None if held is None else ctx.db.get(Employee, held.employee_id)
    taker = work.staff_of(ctx.db, ctx.tenant_id, to)
    if held is None or leaver is None or leaver.party_id != holder:
        raise ActionRefused(_GONE)
    if taker is None:
        raise ActionRefused(NO_POST)
    said = leaver.date_of_leaving or _notice_day(ctx.db, ctx.tenant_id, leaver.id)
    if said is None:
        raise ActionRefused(NO_DAY)
    last = max(said, held.start_date)
    scope = TenantScope(ctx.tenant_id)
    try:
        service.assign_position(
            ctx.db,
            scope=scope,
            command=PositionAssignmentCommand(
                employee_id=taker.id,
                position_id=held.position_id,
                assignment_type=AssignmentType.ACTING,
                start_date=last + timedelta(days=1),
            ),
        )
        if held.end_date is None or held.end_date > last:
            service.end_assignment(
                ctx.db, scope=scope, assignment_id=held.id, end_date=last
            )
    except PeopleError:
        raise ActionRefused(NO_POST) from None


SOURCES = (
    HandoverSource(
        "leave", "Leave to decide", "people.leave.grant", _leave_items, _give_leave
    ),
    HandoverSource("post", "Post", "people.employee.change", _post_items, _give_post),
)

__all__ = ["SOURCES"]
