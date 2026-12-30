"""The tasks given to a person, for who narrows its own records by them. Those
of a project they are only a member or the lead of are not theirs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from dotmac_projects.models import ProjectTask, ProjectTaskAssignee


class OwnTasks:
    def of(self, person_id: UUID) -> tuple[str, Any]:
        """The field a record names a task by, and a select of the ids of the
        tasks this person does or helps with."""
        helps = select(ProjectTaskAssignee.task_id).where(
            ProjectTaskAssignee.assignee_id == person_id
        )
        mine = select(ProjectTask.id).where(
            or_(ProjectTask.assignee_id == person_id, ProjectTask.id.in_(helps))
        )
        return "task_id", mine


__all__ = ["OwnTasks"]
