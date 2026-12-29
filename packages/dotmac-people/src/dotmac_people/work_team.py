"""This module's say on who is in my team: everybody I lead (`team_of`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.waiting import WorkTeam

from dotmac_people.models import Employee
from dotmac_people.queries import team_of
from dotmac_people.service import employee_for_person
from dotmac_people.work import ENDED, day_of


def _reports(ctx: ListContext) -> list[UUID]:
    scope = TenantScope(ctx.tenant_id)
    if employee_for_person(ctx.db, scope=scope, party_id=UUID(ctx.actor_id)) is None:
        return []
    return list(
        ctx.db.scalars(
            sa.select(Employee.party_id).where(
                Employee.tenant_id == ctx.tenant_id,
                Employee.id.in_(
                    team_of(UUID(ctx.actor_id), day_of(ctx.db, ctx.tenant_id))
                ),
            )
        )
    )


def _gone(ctx: ListContext, people: Sequence[UUID]) -> set[UUID]:
    """Whose employment has ended, from the last day on."""
    return set(
        ctx.db.scalars(
            sa.select(Employee.party_id).where(
                Employee.tenant_id == ctx.tenant_id,
                Employee.party_id.in_(people),
                Employee.status.in_(ENDED),
                Employee.date_of_leaving <= day_of(ctx.db, ctx.tenant_id),
            )
        )
    )


TEAM: Final = WorkTeam("people.reports", people=_reports, leads=_reports, gone=_gone)
