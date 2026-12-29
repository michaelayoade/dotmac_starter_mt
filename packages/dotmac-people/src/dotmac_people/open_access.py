"""On "what waits for me": somebody whose last day has passed and whose access
is still open, because closing it failed (the hourly job tries again; the line
leaves when one closing succeeds); and somebody who has left and holds a role,
or can sign in, all the same (given or switched on after the closing)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import Any, Final

from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import (
    ExternalIdentityBinding,
    Party,
    PartyRoleGrant,
    UserCredential,
)
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import LIMIT, MINE, MyTeam, WorkItem, WorkRows
from sqlalchemy import and_, exists, or_, select

from dotmac_people.employed import left
from dotmac_people.handover import RIGHT
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    if view != MINE or not holds(RIGHT):
        return []
    found = ctx.db.execute(
        select(Employee.id, Party.display_name, EmploymentPeriod.ended_on)
        .join(
            Employee,
            (Employee.tenant_id == EmploymentPeriod.tenant_id)
            & (Employee.id == EmploymentPeriod.employee_id),
        )
        .join(
            Party,
            (Party.tenant_id == Employee.tenant_id) & (Party.id == Employee.party_id),
        )
        .where(
            EmploymentPeriod.tenant_id == ctx.tenant_id,
            EmploymentPeriod.closed_at.is_(None),
            # as the job asks it (work.close_due)
            EmploymentPeriod.ended_on
            < company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)),
        )
        .order_by(EmploymentPeriod.ended_on)
        .limit(LIMIT)
    ).all()
    rows = [(*row, "Left, access still open") for row in found]
    rows += [
        (*row, "Left, holds a role or can sign in")
        for row in _left_with_access(ctx, {row[0] for row in found})
    ]
    return [
        WorkItem(
            source="people.open_access",
            record_id=str(employee_id),
            title=name,
            kind=kind,
            held=MINE,
            href=page_of(str(employee_id), kind="people.employee"),
            since=None
            if ended is None
            else datetime.combine(ended, time(), company_zone(ctx.db, ctx.tenant_id)),
        )
        for employee_id, name, ended, kind in rows[:LIMIT]
    ]


def _left_with_access(ctx: ListContext, listed: set[Any]) -> list[Any]:
    """Who has left and still holds any role, or is switched on with a sign-in.
    A closing that hasn't happened yet is the other sort's line."""
    day = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    holds_a_role = exists().where(
        PartyRoleGrant.tenant_id == Party.tenant_id,
        PartyRoleGrant.party_id == Party.id,
    )
    signs_in = and_(
        Party.is_active.is_(True),
        or_(
            *(
                exists().where(
                    model.tenant_id == Party.tenant_id, model.party_id == Party.id
                )
                for model in (UserCredential, ExternalIdentityBinding)
            )
        ),
    )
    closing = select(EmploymentPeriod.employee_id).where(
        EmploymentPeriod.tenant_id == ctx.tenant_id,
        EmploymentPeriod.closed_at.is_(None),
        EmploymentPeriod.taken_back_at.is_(None),
    )
    query = (
        select(Employee.id, Party.display_name, Employee.date_of_leaving)
        .join(
            Party,
            (Party.tenant_id == Employee.tenant_id) & (Party.id == Employee.party_id),
        )
        .where(
            Employee.tenant_id == ctx.tenant_id,
            Employee.party_id.in_(left(ctx.db, ctx.tenant_id, day)),
            Employee.id.not_in(closing),
            or_(holds_a_role, signs_in),
        )
        .order_by(Employee.date_of_leaving.desc())
        .limit(LIMIT)
    )
    return [row for row in ctx.db.execute(query).all() if row[0] not in listed]


OPEN_ACCESS: Final = WorkRows("people.open_access", _rows, model=Employee, right=RIGHT)

__all__ = ["OPEN_ACCESS"]
