"""Project tasks another application may find. A task has no number, so it is
found by its title only, and only where titles are told."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import other_work

from dotmac_projects.contracts import TaskStatus
from dotmac_projects.models import Project, ProjectTask
from dotmac_projects.records import private_projects

FIND_RIGHT: Final = "projects.task.find_share"


def _project(db: Any, tenant_id: UUID, task: Any) -> str:
    if task.project_id is None:
        return ""
    return str(
        db.scalar(
            sa.select(Project.name).where(
                Project.tenant_id == tenant_id, Project.id == task.project_id
            )
        )
        or ""
    )


other_work.can_be_found(
    other_work.Findable(
        "task",
        FIND_RIGHT,
        ProjectTask,
        closed=("completed_at",),
        live=lambda model: (
            model.is_active.is_(True),
            model.status != TaskStatus.CANCELED.value,
            # nothing of a private list is found by another application
            sa.or_(
                model.project_id.is_(None),
                model.project_id.not_in(
                    sa.select(Project.id).where(private_projects())
                ),
            ),
        ),
        project=_project,
    )
)
