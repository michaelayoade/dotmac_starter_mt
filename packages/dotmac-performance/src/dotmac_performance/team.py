"""Who a leader's team is: people's own answer (`team_of`), from the posts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day, default_display
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_people import leader_to_ask, staff_ids_of, staff_seen, team_of
from sqlalchemy import select
from sqlalchemy.orm import Session

#: See and work on the performance of everybody (HR).
EVERYONE: Final = "performance.everyone.read"


def day_for(db: Session | None, person_id: UUID) -> date:
    """The day of the asker's company, for a filter made for them. Where a
    filter is made with no session (a check of the application's own, which
    shows nobody anything) the UTC day."""
    now = datetime.now(UTC)
    if db is None:
        return now.astimezone(default_display().timezone).date()
    company = db.scalar(select(Party.tenant_id).where(Party.id == person_id))
    return (
        now.astimezone(default_display().timezone).date()
        if company is None
        else company_day(db, company, now)
    )


def employee_ids_of(person_id: UUID) -> Any:
    return staff_ids_of(person_id)


def asked_leader(db: Session, tenant_id: UUID, employee_id: UUID) -> UUID | None:
    """The staff id of who is asked about this employee: people's `leader_to_ask`,
    on the company's day."""
    day = company_day(db, tenant_id, datetime.now(UTC))
    found = leader_to_ask(db, tenant_id, employee_id, day)
    return None if found is None else found.employee_id


def leads(ctx: ListContext, employee_id: UUID) -> bool:
    """Whether the person asking leads this employee."""
    person = UUID(ctx.actor_id)
    day = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    seen = staff_seen(ctx.tenant_id).subquery()
    return bool(
        ctx.db.scalar(
            select(seen.c.id).where(
                seen.c.id == employee_id, seen.c.id.in_(team_of(person, day))
            )
        )
    )


def is_me(ctx: ListContext, employee_id: UUID) -> bool:
    seen = staff_seen(ctx.tenant_id).subquery()
    return bool(
        ctx.db.scalar(
            select(seen.c.id).where(
                seen.c.id == employee_id, seen.c.person_id == UUID(ctx.actor_id)
            )
        )
    )


def may_for(ctx: ListContext, employee_id: UUID) -> None:
    """Refuse a staff road for somebody who is neither in the team nor, with the
    right to everybody, somebody else."""
    if not (ctx.can(EVERYONE) or leads(ctx, employee_id)):
        raise ConflictError("This person is not in your team.", code="blocked")


__all__ = [
    "EVERYONE",
    "asked_leader",
    "employee_ids_of",
    "is_me",
    "leads",
    "may_for",
]
