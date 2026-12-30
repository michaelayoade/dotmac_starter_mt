"""Tasks of a marketing campaign, for the module that keeps campaigns: tasks of
their own, about the campaign."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_projects.contracts import TaskCreate
from dotmac_projects.definitions import PROJECT_READ, TASK_CHANGE
from dotmac_projects.models import ProjectTask
from dotmac_projects.service import create_task

__all__ = ["CampaignTasks"]

_KIND = "marketing_campaign"


class CampaignTasks:
    def make(
        self,
        ctx: Any,
        campaign_id: UUID,
        name: str,
        what: str,
        due_at: datetime | None,
    ) -> bool:
        if not ctx.can(TASK_CHANGE):
            return False
        task = create_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaskCreate(
                project_id=None,
                title=what[:200],
                description=f"Task of the campaign: {name}",
                due_at=due_at,
                created_by_id=ctx.actor.id,
                about=(_KIND, campaign_id),
            ),
        )
        task.assignee_id = ctx.actor.id
        ctx.db.flush()
        return True

    def about(
        self, ctx: Any, campaign_id: UUID
    ) -> list[tuple[UUID, datetime, str, str]]:
        if not ctx.can("projects.task.read"):
            return []
        wanted = select(ProjectTask).where(
            ProjectTask.tenant_id == ctx.tenant_id,
            ProjectTask.about_kind == _KIND,
            ProjectTask.about_id == campaign_id,
            ProjectTask.is_active.is_(True),
        )
        # without the right to every project, only one's own tasks
        if not ctx.can(PROJECT_READ):
            wanted = wanted.where(ProjectTask.assignee_id == ctx.actor.id)
        return [
            (row.id, row.due_at or row.created_at, row.title, str(row.status))
            for row in ctx.db.scalars(wanted.order_by(ProjectTask.created_at))
        ]
