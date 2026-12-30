"""Workforce's questions for other modules: named columns, no table rows."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Select, select

from dotmac_workforce.models import WorkforceTeam


def teams_seen(tenant_id: UUID) -> Select[Any]:
    """``id``, ``name``, ``active`` of every team.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    return select(
        WorkforceTeam.id.label("id"),
        WorkforceTeam.name.label("name"),
        WorkforceTeam.active.label("active"),
    ).where(WorkforceTeam.tenant_id == tenant_id)
