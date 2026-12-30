"""A contractor hands in a paper on their project (their portal)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors, ListContext
from sqlalchemy import func, select

from dotmac_projects.contracts import PaperStatus
from dotmac_projects.definitions import JobPaper


def hand_in(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The next paper of the project. The portal has already locked the project,
    so two at once are numbered one after the other."""
    missing = [name for name in ("sort", "note") if not values.get(name)]
    if missing:
        raise FieldErrors(dict.fromkeys(missing, FIELD_ERROR_WORDS["required"]))
    project_id = UUID(str(values["project_id"]))
    last = ctx.db.scalar(
        select(func.max(JobPaper.sequence)).where(
            JobPaper.tenant_id == ctx.tenant_id, JobPaper.project_id == project_id
        )
    )
    ctx.db.add(
        JobPaper(
            id=record_id,
            tenant_id=ctx.tenant_id,
            project_id=project_id,
            sequence=(last or 0) + 1,
            sort=values["sort"],
            note=values["note"],
            route_path=values.get("route_path") or None,
            status=PaperStatus.HANDED_IN.value,
            handed_in_by=UUID(ctx.actor_id),
        )
    )
    ctx.db.flush()
    return record_id
