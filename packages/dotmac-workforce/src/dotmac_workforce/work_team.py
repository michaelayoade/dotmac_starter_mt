"""This module's say on who is in my team: the teams I am in and who else is,
and of the teams whose lead I am, the teams and their members today."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import company_day
from dotmac_kernel.employment import employment_road
from dotmac_kernel.lists import ListContext
from dotmac_kernel.waiting import WorkTeam

from dotmac_workforce.models import TeamMembership, WorkforceTeam


def _teams(ctx: ListContext) -> list[UUID]:
    return list(
        ctx.db.scalars(
            sa.select(TeamMembership.team_id).where(
                TeamMembership.tenant_id == ctx.tenant_id,
                TeamMembership.worker_reference == ctx.actor_id,
                TeamMembership.active.is_(True),
            )
        )
    )


def _led_teams(ctx: ListContext) -> list[UUID]:
    return list(
        ctx.db.scalars(
            sa.select(WorkforceTeam.id).where(
                WorkforceTeam.tenant_id == ctx.tenant_id,
                WorkforceTeam.lead_reference == ctx.actor_id,
                WorkforceTeam.active.is_(True),
            )
        )
    )


def _people(ctx: ListContext) -> list[UUID]:
    return _members(ctx, _teams(ctx))


def _led(ctx: ListContext) -> list[UUID]:
    return _members(ctx, _led_teams(ctx))


def _members(ctx: ListContext, teams: list[UUID]) -> list[UUID]:
    if not teams:
        return []
    found = ctx.db.scalars(
        sa.select(TeamMembership.worker_reference).where(
            TeamMembership.tenant_id == ctx.tenant_id,
            TeamMembership.team_id.in_(teams),
            TeamMembership.active.is_(True),
        )
    )
    people = []
    for reference in found:
        try:
            people.append(UUID(reference))
        except ValueError:  # a worker who is nobody here
            continue
    return _still_here(ctx, people)


def _still_here(ctx: ListContext, people: list[UUID]) -> list[UUID]:
    """Nothing ends a membership when somebody leaves: after their last working
    day they are in no team, whatever it still says. A member never employed
    here stays."""
    road = employment_road()
    if road is None or road.left is None or not people:
        return people
    day = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    gone = set(ctx.db.scalars(road.left(ctx.db, ctx.tenant_id, day)))
    return [person for person in people if person not in gone]


TEAM: Final = WorkTeam(
    "workforce.teams",
    teams=_teams,
    people=_people,
    leads=_led,
    leads_teams=_led_teams,
)
