"""The tasks over time, by who does them: the shared planning page, for every
project or, opened from a project, for that one."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import Party
from dotmac_kernel.page_types import Planning, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import TaskStatus
from dotmac_projects.models import ProjectTask, ProjectTaskDependency

_OVER = (TaskStatus.DONE, TaskStatus.CANCELED)


def _people(db: Session, tenant_id: UUID) -> list[tuple[Any, str, str]]:
    """Whoever has a task that isn't over."""
    busy = select(ProjectTask.assignee_id).where(
        ProjectTask.tenant_id == tenant_id,
        ProjectTask.status.not_in([x.value for x in _OVER]),
    )
    found = db.execute(
        select(Party.id, Party.display_name)
        .where(Party.tenant_id == tenant_id, Party.id.in_(busy))
        .order_by(Party.display_name)
    )
    return [(key, str(name), "") for key, name in found]


def _after(db: Session, tenant_id: UUID, ids: Any) -> dict[UUID, list[UUID]]:
    found = db.execute(
        select(
            ProjectTaskDependency.task_id, ProjectTaskDependency.depends_on_task_id
        ).where(
            ProjectTaskDependency.tenant_id == tenant_id,
            ProjectTaskDependency.task_id.in_(ids),
        )
    )
    said: dict[UUID, list[UUID]] = {}
    for task_id, needs in found:
        said.setdefault(task_id, []).append(needs)
    return said


PLAN: Final = Planning(
    code="projects.plan",
    title=LocalizedText("projects.plan.title", "Project plan"),
    address="/project-plan",
    read="projects.task.read",
    list_code="projects.task",
    start="starts_at",
    who="assignee_id",
    actions=("start", "block", "review", "send_back", "done", "cancel"),
    shown=("title", "project_id", "due_at", "status"),
    people=_people,
    waiting=({"status": "backlog"}, {"status": "todo"}),
    left_out=({"status": TaskStatus.CANCELED.value},),
    narrows=("project_id",),
    end="due_at",
    done="progress",
    after=_after,
)

router = APIRouter(tags=["web"])
page_slot(router, PLAN)

SURFACE: Final = WebSurfaceContribution(
    code="project_plan",
    facet="staff_admin",
    routers=(router,),
    pages=(PLAN.web_page,),
    navigation=(nav_item(PLAN, order=200),),
    supported_ui_contract_versions=frozenset({1}),
)
