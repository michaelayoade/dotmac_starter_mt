"""Teams as people a message can be sent to: the whole team, or who of it is on
duty now. A member whose reference is not a person of the application is
nobody."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workforce.models import (
    TeamMembership,
    WorkforceAvailability,
    WorkforceTeam,
)


def _people(references: Iterable[str]) -> list[UUID]:
    found = []
    for reference in references:
        try:
            found.append(UUID(reference))
        except ValueError:
            continue
    return found


def _members(db: Session, tenant_id: UUID, team_id: UUID) -> list[TeamMembership]:
    return list(
        db.scalars(
            select(TeamMembership).where(
                TeamMembership.tenant_id == tenant_id,
                TeamMembership.team_id == team_id,
                TeamMembership.active.is_(True),
                TeamMembership.left_at.is_(None),
            )
        )
    )


def team(db: Session, tenant_id: UUID, team_id: UUID) -> list[UUID]:
    """Nobody for a team that has ended."""
    held = db.get(WorkforceTeam, team_id)
    if held is None or held.tenant_id != tenant_id or not held.active:
        return []
    return _people(m.worker_reference for m in _members(db, tenant_id, team_id))


def lead(db: Session, tenant_id: UUID, team_id: UUID) -> list[UUID]:
    """The team's leader; nobody for a team that has ended or has none."""
    held = db.get(WorkforceTeam, team_id)
    if held is None or held.tenant_id != tenant_id or not held.active:
        return []
    return _people([held.lead_reference] if held.lead_reference else [])


def on_duty(db: Session, tenant_id: UUID, team_id: UUID) -> list[UUID]:
    """Members marked available whose availability covers now and says yes;
    any covering "no" wins."""
    now = datetime.now(UTC)
    held = [m for m in _members(db, tenant_id, team_id) if m.available]
    said: dict[str, bool] = {}
    for row in db.scalars(
        select(WorkforceAvailability).where(
            WorkforceAvailability.tenant_id == tenant_id,
            WorkforceAvailability.worker_reference.in_(
                [m.worker_reference for m in held]
            ),
            WorkforceAvailability.withdrawn_at.is_(None),
            WorkforceAvailability.starts_at <= now,
            WorkforceAvailability.ends_at > now,
        )
    ):
        said[row.worker_reference] = row.available and said.get(
            row.worker_reference, True
        )
    return _people(m.worker_reference for m in held if said.get(m.worker_reference))


def _teams(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    return [
        (row.id, row.name)
        for row in db.scalars(
            select(WorkforceTeam)
            .where(WorkforceTeam.tenant_id == tenant_id, WorkforceTeam.active.is_(True))
            .order_by(WorkforceTeam.name)
        )
    ]


def team_choices(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    return [(i, f"Team {name}") for i, name in _teams(db, tenant_id)]


def on_duty_choices(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    return [(i, f"On duty in {name}") for i, name in _teams(db, tenant_id)]
