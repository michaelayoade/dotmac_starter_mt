"""Leave over time, by person: the shared planning page over the leave list, so
who sees whose leave, and which of its facts, is the list's."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import Party
from dotmac_kernel.page_types import Planning, nav_item, page_slot
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, LeaveStatus
from dotmac_people.settings import COLLEAGUES_SEE_AWAY, SEE_AWAY

_STANDING = (LeaveStatus.SUBMITTED, LeaveStatus.APPROVED)


def _people(db: Session, tenant_id: UUID) -> list[tuple[Any, str, str]]:
    """Whoever has leave asked or approved."""
    asked = select(LeaveRequest.employee_id).where(
        LeaveRequest.tenant_id == tenant_id, LeaveRequest.status.in_(_STANDING)
    )
    found = db.execute(
        select(Employee.id, Party.display_name)
        .join(
            Party,
            (Party.tenant_id == Employee.tenant_id) & (Party.id == Employee.party_id),
        )
        .where(Employee.tenant_id == tenant_id, Employee.id.in_(asked))
        .order_by(Party.display_name)
    )
    return [(key, str(name), "") for key, name in found]


def _colleagues_away(
    db: Session, tenant_id: UUID, first: date, last: date
) -> set[tuple[UUID, date]]:
    """Where the company lets colleagues see who is away: the person and the day
    of approved leave, and nothing else of it."""
    if not resolve(db, COLLEAGUES_SEE_AWAY, tenant_id=tenant_id):
        return set()
    found = db.execute(
        select(
            LeaveRequest.employee_id, LeaveRequest.from_day, LeaveRequest.until_day
        ).where(
            LeaveRequest.tenant_id == tenant_id,
            LeaveRequest.status == LeaveStatus.APPROVED,
            LeaveRequest.from_day <= last,
            LeaveRequest.until_day >= first,
        )
    )
    return {
        (person, begins + timedelta(days=n))
        for person, begins, ends in (
            (key, max(start, first), min(until, last)) for key, start, until in found
        )
        for n in range((ends - begins).days + 1)
    }


LEAVE_PLAN: Final = Planning(
    code="people.leave_plan",
    title=LocalizedText("people.leave_plan.title", "Leave over time"),
    address="/leave-plan",
    # the cards are the leave list's, for whoever it opens; colleagues' days
    # are for everybody on the staff where the company says so
    read=SEE_AWAY,
    list_code="people.leave_request",
    start="from_day",
    end="until_day",
    who="employee_id",
    actions=("approve", "refuse", "cancel"),
    # the state only: never the reason, nor the kind of leave
    shown=("status",),
    people=_people,
    others=_colleagues_away,
    left_out=(
        {"status": LeaveStatus.REFUSED.value},
        {"status": LeaveStatus.CANCELLED.value},
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, LEAVE_PLAN)

SURFACE: Final = WebSurfaceContribution(
    code="leave_plan",
    facet="staff_admin",
    routers=(router,),
    pages=(LEAVE_PLAN.web_page,),
    navigation=(nav_item(LEAVE_PLAN, order=200),),
    supported_ui_contract_versions=frozenset({1}),
)
