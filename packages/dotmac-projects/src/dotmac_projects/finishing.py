"""What finishing a step does, by hand or because its visit is done."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import acting, record_type
from dotmac_kernel.contributions import partner
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import INSTALLED_EVENT, VISITS_POINT, TaskStatus
from dotmac_projects.models import Project, ProjectTask, ProjectTaskDependency
from dotmac_projects.settings import VISIT_FINISHES_TASK
from dotmac_projects.steps import document_missing

_OVER = (TaskStatus.DONE.value, TaskStatus.CANCELED.value)


#: The two presses that make a step done.
_DONE_BY = ("projects.task.done", "projects.task.own_done")
#: How far a press's line of history lies from the finish it made.
_SAME_FINISH = timedelta(minutes=1)


def marked_done_by(
    db: Session, scope: Any, ids: list[UUID], viewer: Any
) -> dict[UUID, str]:
    """Who pressed it done, from the history. Only the line of this finish
    counts: a step reopened and then finished by its visit names nobody."""
    done = {
        str(task): finished
        for task, finished in db.execute(
            select(ProjectTask.id, ProjectTask.completed_at).where(
                ProjectTask.tenant_id == scope.tenant_id,
                ProjectTask.id.in_(ids),
                ProjectTask.status == TaskStatus.DONE.value,
                ProjectTask.completed_at.is_not(None),
            )
        )
    }
    if not done:
        return {}
    last: dict[str, str] = {}
    for task, who, at in db.execute(
        select(AuditEvent.entity_id, AuditEvent.actor_id, AuditEvent.occurred_at)
        .where(
            AuditEvent.tenant_id == scope.tenant_id,
            # a command's line says the bare table name or the full one
            AuditEvent.entity_type.in_(
                (ProjectTask.__tablename__, record_type(ProjectTask.__table__))
            ),
            AuditEvent.entity_id.in_(list(done)),
            AuditEvent.action.in_(_DONE_BY),
            AuditEvent.actor_type == "user",
            AuditEvent.occurred_at >= min(done.values()) - _SAME_FINISH,
        )
        .order_by(AuditEvent.occurred_at)
    ):
        if who and abs(at - done[task]) <= _SAME_FINISH:
            last[task] = who
    names = {
        str(party): name
        for party, name in db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id,
                Party.id.in_([UUID(one) for one in set(last.values())]),
            )
        )
    }
    return {UUID(task): names[who] for task, who in last.items() if who in names}


def waits_for_another(db: Session, task: ProjectTask) -> bool:
    return (
        db.scalar(
            select(ProjectTaskDependency.depends_on_task_id)
            .join(
                ProjectTask,
                (ProjectTask.tenant_id == ProjectTaskDependency.tenant_id)
                & (ProjectTask.id == ProjectTaskDependency.depends_on_task_id),
            )
            .where(
                ProjectTaskDependency.tenant_id == task.tenant_id,
                ProjectTaskDependency.task_id == task.id,
                (ProjectTask.is_active.is_(False))
                | (ProjectTask.status != TaskStatus.DONE.value),
            )
            .limit(1)
        )
        is not None
    )


#: What a step refuses, said once for its own page and for the staff list.
WAITS = "It waits for another task."
OPEN_PART = "A part of it is open."
PROJECT_FINISHED = "Reopen the project first."
NOT_WAITING = "It has moved since: look again."


def unfinished(db: Session, task: ProjectTask) -> str | None:
    """Not done while a part of it is open, it waits, or its paper is missing."""
    if has_open_part(db, task):
        return OPEN_PART
    if waits_for_another(db, task):
        return WAITS
    return document_missing(db, task)


def finished_project(db: Session, task: ProjectTask) -> str | None:
    """A finished project is fixed: its tasks come back after it does."""
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is not None and project.status in ("completed", "canceled"):
        return PROJECT_FINISHED
    return None


def has_open_part(db: Session, task: ProjectTask) -> bool:
    return (
        db.scalar(
            select(ProjectTask.id)
            .where(
                ProjectTask.tenant_id == task.tenant_id,
                ProjectTask.parent_task_id == task.id,
                ProjectTask.status.not_in(_OVER),
            )
            .limit(1)
        )
        is not None
    )


def say_installed(db: Session, task: ProjectTask) -> None:
    """For a marked step of a sold project: whoever gives the service of that
    line hears it. Without a sold line there is nothing to name."""
    if not task.starts_service or task.project_id is None:
        return
    project = db.get(Project, task.project_id)
    if project is None or project.order_line_id is None:
        return
    enqueue_event(
        db,
        tenant_id=task.tenant_id,
        event_type=INSTALLED_EVENT,
        payload={
            "project_id": str(project.id),
            "task_id": str(task.id),
            "order_line_id": str(project.order_line_id),
        },
    )


def _visit_now(event: Any, db: Session) -> tuple[bool, datetime | None]:
    """``(it can be asked, when the visit is finished as it stands now)``.
    Events are heard when due, not in order: a retried one says what was true
    then, and never overwrites what is true now."""
    visit_id = event.payload.get("visit_id")
    asked = partner(VISITS_POINT) if visit_id else None
    if asked is None:
        return False, None
    return True, asked.finished_at(db, event.tenant_id, UUID(str(visit_id)))


def _done_at(event: Any) -> datetime:
    """When the visit was done, not when this is heard, where the visit can't be
    asked. An event that does not say was written at that moment."""
    said = event.payload.get("done_at")
    if said:
        return datetime.fromisoformat(said)
    return getattr(event, "created_at", None) or datetime.now(UTC)


def visit_done(event: Any, db: Session) -> None:
    """The visit a step asked for is done, so the step is. One that waits for
    another task, or has an open part, is left for a person."""
    said = event.payload.get("task_id")
    if not said or not resolve(db, VISIT_FINISHES_TASK, tenant_id=event.tenant_id):
        return
    task = db.scalar(
        select(ProjectTask)
        .where(
            ProjectTask.tenant_id == event.tenant_id,
            ProjectTask.id == UUID(str(said)),
        )
        .with_for_update()
    )
    if task is None or not task.is_active or task.status in _OVER:
        return
    if has_open_part(db, task) or waits_for_another(db, task):
        return
    # asked with the step held
    can_ask, finished = _visit_now(event, db)
    if can_ask and finished is None:
        return  # sent back since: refused work finishes nothing
    # imported here: the manifest stands on this package
    from dotmac_projects.manifest import module

    # nobody pressed "Done": the visit did
    with acting(db, module, ProjectTask, "done", cause="visit_done"):
        task.status = TaskStatus.DONE.value
        task.completed_at = finished or _done_at(event)
    say_installed(db, task)
    db.flush()


#: A later step in one of these has not begun.
_NOT_BEGUN = (
    TaskStatus.TODO.value,
    TaskStatus.BACKLOG.value,
    TaskStatus.BLOCKED.value,
    TaskStatus.CANCELED.value,
)


def _gone_on(db: Session, task: ProjectTask) -> bool:
    """Whether something has been built on the step since it was done."""
    project = db.get(Project, task.project_id) if task.project_id else None
    if project is not None and project.status in ("completed", "canceled"):
        return True
    whole = db.get(ProjectTask, task.parent_task_id) if task.parent_task_id else None
    if whole is not None and whole.status in _OVER:
        return True
    return (
        db.scalar(
            select(ProjectTask.id)
            .join(
                ProjectTaskDependency,
                (ProjectTaskDependency.tenant_id == ProjectTask.tenant_id)
                & (ProjectTaskDependency.task_id == ProjectTask.id),
            )
            .where(
                ProjectTaskDependency.tenant_id == task.tenant_id,
                ProjectTaskDependency.depends_on_task_id == task.id,
                ProjectTask.status.not_in(_NOT_BEGUN),
            )
            .limit(1)
        )
        is not None
    )


def _done_since(task: ProjectTask, moment: str | None) -> bool:
    """Finished after ``moment``: a later step, which a late event leaves."""
    at = task.completed_at
    if moment is None or at is None:
        return False
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return at > datetime.fromisoformat(moment)


def visit_sent_back(event: Any, db: Session) -> None:
    """The step the visit finished is open again. Where work has gone on since,
    it stays done and a person decides."""
    said = event.payload.get("task_id")
    if not said or not resolve(db, VISIT_FINISHES_TASK, tenant_id=event.tenant_id):
        return
    task = db.scalar(
        select(ProjectTask)
        .where(
            ProjectTask.tenant_id == event.tenant_id,
            ProjectTask.id == UUID(str(said)),
        )
        .with_for_update()
    )
    if task is None or not task.is_active or task.status != TaskStatus.DONE.value:
        return
    if _done_since(task, event.payload.get("sent_back_at")):
        return
    if _visit_now(event, db)[1] is not None:
        return  # done again since: the step stays done
    # the step says why, whether or not it can be opened
    task.sent_back_because = "Its visit was sent back as not good."
    if not _gone_on(db, task):
        # imported here: the manifest stands on this package
        from dotmac_projects.manifest import module

        with acting(db, module, ProjectTask, "reopen", cause="visit_sent_back"):
            task.status = TaskStatus.TODO.value
            task.completed_at = None
    db.flush()


def plan_chosen(event: Any, db: Session) -> None:
    """Staff said which plan an installation is for: a marked step already done
    says so again, now that the service can be named."""
    for task in db.scalars(
        select(ProjectTask)
        .join(
            Project,
            (Project.tenant_id == ProjectTask.tenant_id)
            & (Project.id == ProjectTask.project_id),
        )
        .where(
            ProjectTask.tenant_id == event.tenant_id,
            Project.order_line_id == UUID(str(event.payload["line_id"])),
            ProjectTask.status == TaskStatus.DONE.value,
            ProjectTask.starts_service.is_(True),
        )
    ):
        say_installed(db, task)
