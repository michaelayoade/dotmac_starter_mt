"""Installation steps done, read again: for the daily catch-up of who listens to
``INSTALLED_EVENT``. Only reads."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import ProjectStatus, TaskStatus
from dotmac_projects.models import Project, ProjectTask


class InstalledSteps:
    def ready(
        self, db: Session, tenant_id: UUID, since: datetime
    ) -> list[tuple[UUID, datetime]]:
        """``(sold line, when its marked step was done)`` since then."""
        found = db.execute(
            select(Project.order_line_id, ProjectTask.completed_at)
            .join(
                ProjectTask,
                (ProjectTask.tenant_id == Project.tenant_id)
                & (ProjectTask.project_id == Project.id),
            )
            .where(
                Project.tenant_id == tenant_id,
                Project.order_line_id.is_not(None),
                ProjectTask.starts_service.is_(True),
                ProjectTask.status == TaskStatus.DONE.value,
                ProjectTask.completed_at >= since,
            )
            .order_by(ProjectTask.completed_at)
        )
        return [(line, at) for line, at in found]


def done_for(db: Session, tenant_id: UUID, line_ids: Sequence[UUID]) -> list[UUID]:
    """Of these sold lines, those whose marked step is done."""
    return list(
        db.scalars(
            select(Project.order_line_id)
            .join(
                ProjectTask,
                (ProjectTask.tenant_id == Project.tenant_id)
                & (ProjectTask.project_id == Project.id),
            )
            .where(
                Project.tenant_id == tenant_id,
                Project.order_line_id.in_(list(line_ids)),
                ProjectTask.starts_service.is_(True),
                ProjectTask.status == TaskStatus.DONE.value,
            )
            .distinct()
        )
    )


class OpenSteps:
    """``services.expected_work``: the installation steps of sold lines that
    nobody has finished or cancelled."""

    def waiting(
        self,
        db: Session,
        tenant_id: UUID,
        refs: list[str],
        of_line: Callable[[UUID], UUID | None],
    ) -> list[str]:
        found = db.execute(
            select(Project.order_line_id, Project.name, ProjectTask.title)
            .join(
                ProjectTask,
                (ProjectTask.tenant_id == Project.tenant_id)
                & (ProjectTask.project_id == Project.id),
            )
            .where(
                Project.tenant_id == tenant_id,
                Project.order_line_id.is_not(None),
                Project.is_active.is_(True),
                Project.status != ProjectStatus.CANCELED.value,
                ProjectTask.starts_service.is_(True),
                ProjectTask.is_active.is_(True),
                ProjectTask.status.not_in(
                    (TaskStatus.DONE.value, TaskStatus.CANCELED.value)
                ),
            )
            .order_by(Project.name, ProjectTask.title)
        ).all()
        return [
            f"project step '{step}' of {project}"
            for line, project, step in found
            if str(of_line(line)) in refs
        ]


__all__ = ["InstalledSteps", "OpenSteps", "done_for"]
