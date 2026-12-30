"""Flush-only persistence owner for projects, tasks, and templates."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting, record_type
from dotmac_kernel.messaging.outbox import enqueue_event
from sqlalchemy import delete, literal, select, tuple_
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from dotmac_projects.contracts import (
    COMMENT_ERASE_PERMISSION,
    VISIT_ASKED_EVENT,
    ActorPermissionReader,
    CommentCreate,
    CommentPage,
    CommentPosition,
    CommentRecord,
    DependencySpec,
    DependencyType,
    Priority,
    ProjectCreate,
    ProjectStatus,
    TaskCreate,
    TaskSnapshot,
    TaskStatus,
    TemplateDefinition,
    TemplateDependency,
    TemplateTask,
)
from dotmac_projects.finishing import (
    NOT_WAITING,
    finished_project,
    say_installed,
    unfinished,
)
from dotmac_projects.lifecycle import (
    CHANGED_MEANWHILE,
    ProjectLifecycleError,
    RelationshipConflict,
    StaleState,
    schedule_template,
    transition_project,
    transition_task,
    validate_dependency_replacement,
)
from dotmac_projects.models import (
    Project,
    ProjectComment,
    ProjectTask,
    ProjectTaskAssignee,
    ProjectTaskDependency,
    ProjectTemplate,
    ProjectTemplateTask,
    ProjectTemplateTaskDependency,
)
from dotmac_projects.steps import document_missing, who_does


class DocumentMissing(ProjectLifecycleError):
    """The task collects a document and holds none."""


class ProjectNotFound(LookupError):
    """The requested active aggregate member is absent from this tenant."""


class CommentNotFound(ProjectNotFound):
    """The comment is absent from this tenant."""


class CommentPermissionDenied(PermissionError):
    """Erasing comment text needs a permission the actor does not hold."""


class CommentAlreadyWithdrawn(ProjectLifecycleError):
    """Another withdrawal (or erasure) won; the record names that actor."""


_OVER = (TaskStatus.DONE.value, TaskStatus.CANCELED.value)


def _clean(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} must not be blank")
    return cleaned


def _project(db: Session, tenant_id: UUID, project_id: UUID) -> Project:
    row = db.scalar(
        select(Project)
        .where(Project.tenant_id == tenant_id, Project.id == project_id)
        .with_for_update()
        # read again once held: the session may have read it before
        .execution_options(populate_existing=True)
    )
    if row is None or not row.is_active:
        raise ProjectNotFound("active project not found")
    return row


def _task_scope(
    db: Session, tenant_id: UUID, task_id: UUID
) -> tuple[Project | None, ProjectTask]:
    found = db.execute(
        select(ProjectTask.project_id).where(
            ProjectTask.tenant_id == tenant_id, ProjectTask.id == task_id
        )
    ).first()
    if found is None:
        raise ProjectNotFound("active project task not found")
    project = None if found[0] is None else _project(db, tenant_id, found[0])
    task = db.scalar(
        select(ProjectTask)
        .where(ProjectTask.tenant_id == tenant_id, ProjectTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None or not task.is_active:
        raise ProjectNotFound("active project task not found")
    if task.project_id != (None if project is None else project.id):
        raise RelationshipConflict(
            "task project changed while acquiring locks", said=CHANGED_MEANWHILE
        )
    return project, task


def create_project(db: Session, *, tenant_id: UUID, command: ProjectCreate) -> Project:
    row = Project(
        tenant_id=tenant_id,
        code=_clean(command.code, "project code"),
        name=_clean(command.name, "project name"),
        description=command.description,
        status=command.status.value,
        priority=command.priority.value,
        starts_at=command.starts_at,
        due_at=command.due_at,
        created_by_id=command.created_by_id,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def cancel_rest(db: Session, project: Project) -> None:
    """A list taken back: the project and what is left on it are cancelled by
    their own actions; what was done stays done."""
    # imported here: the manifest stands on this package
    from dotmac_projects.manifest import module

    with acting(db, module, ProjectTask, "cancel", cause="list_taken_back"):
        for task in db.scalars(
            select(ProjectTask)
            .where(
                ProjectTask.tenant_id == project.tenant_id,
                ProjectTask.project_id == project.id,
                ProjectTask.status.not_in(_OVER),
            )
            .with_for_update()
        ):
            task.status = TaskStatus.CANCELED.value
    with acting(db, module, Project, "cancel", cause="list_taken_back"):
        project.status, project.is_active = ProjectStatus.CANCELED.value, False


def transition_project_status(
    db: Session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    expected: ProjectStatus,
    requested: ProjectStatus,
    occurred_at: datetime,
) -> Project:
    row = _project(db, tenant_id, project_id)
    row.status = transition_project(
        ProjectStatus(row.status), requested, expected=expected
    ).value
    row.completed_at = occurred_at if requested is ProjectStatus.COMPLETED else None
    db.flush()
    return row


def _validate_parent(
    db: Session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    task_id: UUID | None,
    parent_task_id: UUID,
) -> None:
    visited: set[UUID] = set()
    current_id: UUID | None = parent_task_id
    while current_id is not None:
        if current_id == task_id:
            raise RelationshipConflict(
                "parent relationship would create a cycle",
                said="A task can't stand under itself.",
            )
        if current_id in visited:
            raise RelationshipConflict("existing parent relationship contains a cycle")
        visited.add(current_id)
        parent = db.scalar(
            select(ProjectTask)
            .where(
                ProjectTask.tenant_id == tenant_id,
                ProjectTask.id == current_id,
            )
            .with_for_update()
        )
        if parent is None or not parent.is_active:
            raise ProjectNotFound("active parent task not found")
        if parent.project_id != project_id:
            raise RelationshipConflict(
                "parent task must belong to the same project",
                said="Choose a parent task of the same project.",
            )
        current_id = parent.parent_task_id


def create_task(db: Session, *, tenant_id: UUID, command: TaskCreate) -> ProjectTask:
    project = (
        None
        if command.project_id is None
        else _project(db, tenant_id, command.project_id)
    )
    if command.parent_task_id is not None:
        if project is None:
            raise RelationshipConflict(
                "a task of its own has no parent task",
                said="A task of its own has no parent task.",
            )
        _validate_parent(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            task_id=None,
            parent_task_id=command.parent_task_id,
        )
    if command.effort_hours < 0:
        raise ValueError("task effort_hours must be non-negative")
    row = ProjectTask(
        tenant_id=tenant_id,
        project_id=None if project is None else project.id,
        parent_task_id=command.parent_task_id,
        title=_clean(command.title, "task title"),
        description=command.description,
        status=command.status.value,
        priority=command.priority.value,
        effort_hours=command.effort_hours,
        starts_at=command.starts_at,
        due_at=command.due_at,
        created_by_id=command.created_by_id,
        about_kind=command.about[0] if command.about else None,
        about_id=command.about[1] if command.about else None,
        assignee_id=command.assignee_id,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def transition_task_status(
    db: Session,
    *,
    tenant_id: UUID,
    task_id: UUID,
    expected: TaskStatus,
    requested: TaskStatus,
    occurred_at: datetime,
) -> ProjectTask:
    project, task = _task_scope(db, tenant_id, task_id)
    if requested is TaskStatus.DONE and (why := document_missing(db, task)):
        raise DocumentMissing(why, said=why)
    blockers = (
        ()
        if project is None
        else db.scalars(
            select(ProjectTaskDependency.depends_on_task_id)
            .join(
                ProjectTask,
                (
                    (ProjectTask.tenant_id == ProjectTaskDependency.tenant_id)
                    & (ProjectTask.project_id == ProjectTaskDependency.project_id)
                    & (ProjectTask.id == ProjectTaskDependency.depends_on_task_id)
                ),
            )
            .where(
                ProjectTaskDependency.tenant_id == tenant_id,
                ProjectTaskDependency.project_id == project.id,
                ProjectTaskDependency.task_id == task.id,
                (ProjectTask.is_active.is_(False))
                | (ProjectTask.status != TaskStatus.DONE.value),
            )
            .order_by(ProjectTaskDependency.depends_on_task_id)
        ).all()
    )
    task.status = transition_task(
        TaskStatus(task.status),
        requested,
        expected=expected,
        incomplete_dependency_ids=blockers,
    ).value
    task.completed_at = occurred_at if requested is TaskStatus.DONE else None
    if requested is TaskStatus.DONE:
        say_installed(db, task)
    db.flush()
    return task


def hand_task(
    db: Session, *, tenant_id: UUID, task_id: UUID, holder: UUID, to: UUID
) -> bool:
    """Give an open task of ``holder`` to somebody else; False when it is not
    theirs or not open any more."""
    _project_of, task = _task_scope(db, tenant_id, task_id)
    if task.assignee_id != holder or task.status in _OVER:
        return False
    task.assignee_id = to
    db.flush()
    return True


def hand_project(
    db: Session, *, tenant_id: UUID, project_id: UUID, holder: UUID, to: UUID
) -> bool:
    project = _project(db, tenant_id, project_id)
    if project.owner_id != holder:
        return False
    project.owner_id = to
    db.flush()
    return True


def add_task_dependency(
    db: Session,
    *,
    tenant_id: UUID,
    task_id: UUID,
    dependency: DependencySpec,
) -> ProjectTaskDependency:
    """One more thing a task waits for, checked like a whole new set (same
    project, no circle). The ones it has stay as they are."""
    _, task = _task_scope(db, tenant_id, task_id)
    tasks = db.scalars(
        select(ProjectTask)
        .where(
            ProjectTask.tenant_id == tenant_id,
            ProjectTask.project_id == task.project_id,
        )
        .order_by(ProjectTask.id)
        .with_for_update()
    ).all()
    rows = db.scalars(
        select(ProjectTaskDependency).where(
            ProjectTaskDependency.tenant_id == tenant_id,
            ProjectTaskDependency.project_id == task.project_id,
        )
    ).all()
    edges: dict[UUID, set[UUID]] = {}
    for row in rows:
        edges.setdefault(row.task_id, set()).add(row.depends_on_task_id)
    snapshots = {
        row.id: TaskSnapshot(
            id=row.id,
            project_id=task.project_id,
            status=TaskStatus(row.status),
            active=row.is_active,
        )
        for row in tasks
    }
    held = [
        DependencySpec(
            row.depends_on_task_id, DependencyType(row.dependency_type), row.lag_days
        )
        for row in rows
        if row.task_id == task.id
    ]
    validate_dependency_replacement(
        snapshots[task.id],
        [*held, dependency],
        tasks=snapshots,
        existing_edges=edges,
    )
    made = ProjectTaskDependency(
        tenant_id=tenant_id,
        project_id=task.project_id,
        task_id=task.id,
        depends_on_task_id=dependency.depends_on_task_id,
        dependency_type=dependency.dependency_type.value,
        lag_days=dependency.lag_days,
    )
    db.add(made)
    db.flush()
    return made


def replace_task_dependencies(
    db: Session,
    *,
    tenant_id: UUID,
    task_id: UUID,
    expected_status: TaskStatus,
    dependencies: Iterable[DependencySpec],
) -> ProjectTask:
    _, task = _task_scope(db, tenant_id, task_id)
    if TaskStatus(task.status) is not expected_status:
        raise StaleState(
            f"task status expected {expected_status.value}, found {task.status}",
            said=CHANGED_MEANWHILE,
        )
    tasks = db.scalars(
        select(ProjectTask)
        .where(
            ProjectTask.tenant_id == tenant_id,
            ProjectTask.project_id == task.project_id,
        )
        .order_by(ProjectTask.id)
        .with_for_update()
    ).all()
    snapshots = {
        row.id: TaskSnapshot(
            id=row.id,
            project_id=task.project_id,
            status=TaskStatus(row.status),
            active=row.is_active,
        )
        for row in tasks
    }
    rows = db.scalars(
        select(ProjectTaskDependency).where(
            ProjectTaskDependency.tenant_id == tenant_id,
            ProjectTaskDependency.project_id == task.project_id,
        )
    ).all()
    edges: dict[UUID, set[UUID]] = {}
    for row in rows:
        edges.setdefault(row.task_id, set()).add(row.depends_on_task_id)
    reviewed = validate_dependency_replacement(
        snapshots[task.id],
        dependencies,
        tasks=snapshots,
        existing_edges=edges,
    )
    db.execute(
        delete(ProjectTaskDependency).where(
            ProjectTaskDependency.tenant_id == tenant_id,
            ProjectTaskDependency.task_id == task.id,
        )
    )
    for item in reviewed:
        db.add(
            ProjectTaskDependency(
                tenant_id=tenant_id,
                project_id=task.project_id,
                task_id=task.id,
                depends_on_task_id=item.depends_on_task_id,
                dependency_type=item.dependency_type.value,
                lag_days=item.lag_days,
            )
        )
    db.flush()
    return task


def replace_task_assignees(
    db: Session,
    *,
    tenant_id: UUID,
    task_id: UUID,
    assignee_ids: Iterable[UUID],
) -> tuple[UUID, ...]:
    _, task = _task_scope(db, tenant_id, task_id)
    reviewed = tuple(dict.fromkeys(assignee_ids))
    db.execute(
        delete(ProjectTaskAssignee).where(
            ProjectTaskAssignee.tenant_id == tenant_id,
            ProjectTaskAssignee.task_id == task.id,
        )
    )
    for assignee_id in reviewed:
        db.add(
            ProjectTaskAssignee(
                tenant_id=tenant_id,
                project_id=task.project_id,
                task_id=task.id,
                assignee_id=assignee_id,
            )
        )
    db.flush()
    return reviewed


def create_template(
    db: Session, *, tenant_id: UUID, definition: TemplateDefinition
) -> ProjectTemplate:
    # Validates unique keys, references and cycles before any row is staged.
    schedule_template(
        datetime(2000, 1, 1, tzinfo=UTC), definition.tasks, definition.dependencies
    )
    template = ProjectTemplate(
        tenant_id=tenant_id,
        code=_clean(definition.code, "template code"),
        name=_clean(definition.name, "template name"),
        description=definition.description,
        is_active=True,
    )
    db.add(template)
    db.flush()
    by_key: dict[str, ProjectTemplateTask] = {}
    for task_definition in definition.tasks:
        row = ProjectTemplateTask(
            tenant_id=tenant_id,
            template_id=template.id,
            key=task_definition.key,
            title=task_definition.title,
            description=task_definition.description,
            status=task_definition.status.value,
            priority=task_definition.priority.value,
            sort_order=task_definition.sort_order,
            days=task_definition.days,
            effort_hours=task_definition.effort_hours,
            is_active=True,
        )
        db.add(row)
        db.flush()
        by_key[task_definition.key] = row
    for dependency_definition in definition.dependencies:
        db.add(
            ProjectTemplateTaskDependency(
                tenant_id=tenant_id,
                template_id=template.id,
                template_task_id=by_key[dependency_definition.task_key].id,
                depends_on_template_task_id=by_key[
                    dependency_definition.depends_on_key
                ].id,
                dependency_type=dependency_definition.dependency_type.value,
                lag_days=dependency_definition.lag_days,
            )
        )
    db.flush()
    return template


def instantiate_template(
    db: Session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    template_id: UUID,
    starts_at: datetime | None = None,
    after: Callable[[datetime, int], datetime] | None = None,
) -> tuple[ProjectTask, ...]:
    """``after(start, days)`` says when a step of so many days is due; without
    it the days are calendar days."""
    project = _project(db, tenant_id, project_id)
    template = db.scalar(
        select(ProjectTemplate)
        .where(
            ProjectTemplate.tenant_id == tenant_id,
            ProjectTemplate.id == template_id,
            ProjectTemplate.is_active.is_(True),
        )
        .with_for_update()
    )
    if template is None:
        raise ProjectNotFound("active project template not found")
    template_tasks = db.scalars(
        select(ProjectTemplateTask)
        .where(
            ProjectTemplateTask.tenant_id == tenant_id,
            ProjectTemplateTask.template_id == template.id,
            ProjectTemplateTask.is_active.is_(True),
        )
        .order_by(ProjectTemplateTask.sort_order, ProjectTemplateTask.key)
    ).all()
    dependencies = db.scalars(
        select(ProjectTemplateTaskDependency).where(
            ProjectTemplateTaskDependency.tenant_id == tenant_id,
            ProjectTemplateTaskDependency.template_id == template.id,
        )
    ).all()
    task_by_id = {row.id: row for row in template_tasks}
    task_values = tuple(
        TemplateTask(
            key=row.key,
            title=row.title,
            effort_hours=row.effort_hours,
            sort_order=row.sort_order,
            days=row.days,
            description=row.description,
            status=TaskStatus(row.status),
            priority=Priority(row.priority),
        )
        for row in template_tasks
    )
    dependency_values = tuple(
        TemplateDependency(
            task_key=task_by_id[row.template_task_id].key,
            depends_on_key=task_by_id[row.depends_on_template_task_id].key,
            dependency_type=DependencyType(row.dependency_type),
            lag_days=row.lag_days,
        )
        for row in dependencies
    )
    schedule_start = starts_at or project.starts_at
    if schedule_start is None:
        raise RelationshipConflict(
            "template instantiation needs an explicit or project start time",
            said="Give a start date.",
        )
    schedule = {
        row.key: row
        for row in schedule_template(
            schedule_start, task_values, dependency_values, after=after
        )
    }
    created_by_key: dict[str, ProjectTask] = {}
    for source in template_tasks:
        timing = schedule[source.key]
        assignee_id, helpers, because = who_does(db, project, source)
        task = ProjectTask(
            tenant_id=tenant_id,
            project_id=project.id,
            template_task_id=source.id,
            assignee_id=assignee_id,
            document=source.document,
            document_optional=source.document_optional,
            given_because=because,
            title=source.title,
            description=source.description,
            status=source.status,
            priority=source.priority,
            effort_hours=source.effort_hours,
            starts_service=source.starts_service,
            starts_at=timing.starts_at,
            due_at=timing.due_at,
            is_active=True,
        )
        db.add(task)
        db.flush()
        db.add_all(
            ProjectTaskAssignee(
                tenant_id=tenant_id,
                project_id=project.id,
                task_id=task.id,
                assignee_id=helper,
            )
            for helper in helpers
        )
        created_by_key[source.key] = task
        if source.opens_visit:
            # whoever does visits hears it; without them nothing happens
            enqueue_event(
                db,
                tenant_id=tenant_id,
                event_type=VISIT_ASKED_EVENT,
                payload={
                    "project_id": str(project.id),
                    "task_id": str(task.id),
                    "title": task.title,
                    "customer_id": (
                        str(project.customer_id) if project.customer_id else None
                    ),
                    "order_line_id": (
                        str(project.order_line_id) if project.order_line_id else None
                    ),
                },
            )
    for item in dependency_values:
        db.add(
            ProjectTaskDependency(
                tenant_id=tenant_id,
                project_id=project.id,
                task_id=created_by_key[item.task_key].id,
                depends_on_task_id=created_by_key[item.depends_on_key].id,
                dependency_type=item.dependency_type.value,
                lag_days=item.lag_days,
            )
        )
    db.flush()
    return tuple(created_by_key[row.key] for row in template_tasks)


# --- comments ----------------------------------------------------------------

_MAX_PAGE = 500


def _comment_body(value: str) -> str:
    """Refuse text that is blank or that PostgreSQL cannot store; never strip it."""
    if not isinstance(value, str):
        raise TypeError("comment body must be text")
    if "\x00" in value:
        raise ValueError("comment body contains an unstorable character")
    if not value.strip():
        raise ValueError("comment body must not be blank")
    return value


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _comment_record(row: ProjectComment) -> CommentRecord:
    withdrawn = row.withdrawn_at is not None
    return CommentRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        project_id=row.project_id,
        task_id=row.task_id,
        body=None if withdrawn else row.body,
        is_internal=row.is_internal,
        author_id=row.author_id,
        created_at=_aware(row.created_at),
        updated_at=_aware(row.updated_at),
        withdrawn_at=_aware(row.withdrawn_at) if row.withdrawn_at else None,
        withdrawn_by_id=row.withdrawn_by_id,
    )


def _flush_comment(db: Session) -> None:
    try:
        db.flush()
    except DBAPIError as exc:
        # SQLAlchemy prints the statement's parameters in the error text, and
        # they hold the comment.  Keep the type and hide the parameters.
        exc.hide_parameters = True
        raise


def _share_active_project(db: Session, tenant_id: UUID, project_id: UUID) -> Project:
    """Read the project under FOR SHARE so it cannot be deactivated before the save."""
    row = db.scalar(
        select(Project)
        .where(Project.tenant_id == tenant_id, Project.id == project_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if row is None or not row.is_active:
        raise ProjectNotFound("active project not found")
    return row


def _share_active_task(
    db: Session, tenant_id: UUID, project_id: UUID | None, task_id: UUID
) -> ProjectTask:
    row = db.scalar(
        select(ProjectTask)
        .where(
            ProjectTask.tenant_id == tenant_id,
            ProjectTask.project_id == project_id,
            ProjectTask.id == task_id,
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if row is None or not row.is_active:
        raise ProjectNotFound("active project task not found")
    return row


def add_comment(
    db: Session, *, tenant_id: UUID, command: CommentCreate
) -> CommentRecord:
    """Add a comment to a project, or to one of its tasks.

    Refuses a blank body and an inactive project or task; a completed or canceled
    project is allowed.  The creation time is the database's, never the caller's.
    """
    body = _comment_body(command.body)
    if not isinstance(command.is_internal, bool):
        raise TypeError("is_internal must be True or False")
    if command.project_id is not None:
        _share_active_project(db, tenant_id, command.project_id)
    elif command.task_id is None:
        raise ProjectNotFound("a comment is on a project or a task")
    if command.task_id is not None:
        _share_active_task(db, tenant_id, command.project_id, command.task_id)
    row = ProjectComment(
        tenant_id=tenant_id,
        project_id=command.project_id,
        task_id=command.task_id,
        body=body,
        is_internal=command.is_internal,
        author_id=command.author_id,
    )
    db.add(row)
    _flush_comment(db)
    return _comment_record(row)


def withdraw_comment(
    db: Session,
    *,
    tenant_id: UUID,
    comment_id: UUID,
    actor_id: UUID,
    occurred_at: datetime,
    erase: bool = False,
    permissions: ActorPermissionReader | None = None,
) -> CommentRecord:
    """Withdraw a comment once; with ``erase`` also blank its text.

    Erasing needs ``COMMENT_ERASE_PERMISSION``, checked through ``permissions``
    before any read or write: with no reader wired, or when the actor does not
    hold it, the command refuses and nothing changes.  A plain withdrawal needs
    no permission here; who may withdraw is the product's decision.

    The row is read FOR UPDATE and refreshed, so of two withdrawals at once one
    wins and the other raises ``CommentAlreadyWithdrawn``.  Erasing an already
    withdrawn comment whose text is still held is allowed once, and keeps the
    first actor.  Who may withdraw is the caller's decision; erasing needs the
    declared permission.
    """
    if occurred_at.tzinfo is None:
        raise ValueError("occurred_at must be timezone-aware")
    if erase:
        if permissions is None:
            raise CommentPermissionDenied(
                "no permission reader is wired; comment text cannot be erased"
            )
        if not permissions.holds(
            tenant_id=tenant_id,
            actor_ref=str(actor_id),
            code=COMMENT_ERASE_PERMISSION,
        ):
            raise CommentPermissionDenied(
                "the actor does not hold the comment erase permission"
            )
    row = db.scalar(
        select(ProjectComment)
        .where(ProjectComment.tenant_id == tenant_id, ProjectComment.id == comment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise CommentNotFound("comment not found")
    if row.withdrawn_at is None:
        row.withdrawn_at = occurred_at
        row.withdrawn_by_id = actor_id
        if erase:
            row.body = None
    elif erase and row.body is not None:
        row.body = None
    else:
        raise CommentAlreadyWithdrawn("comment is already withdrawn")
    _flush_comment(db)
    return _comment_record(row)


def list_comments(
    db: Session,
    *,
    tenant_id: UUID,
    project_id: UUID | None,
    task_id: UUID | None,
    include_internal: bool,
    limit: int = 100,
    after: CommentPosition | None = None,
) -> CommentPage:
    """Oldest first.  ``task_id=None`` lists the project's own comments only.

    A withdrawn comment keeps its line but carries no text.  Internal comments
    appear only when ``include_internal`` is true; the product decides who may
    ask for them.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if not 1 <= limit <= _MAX_PAGE:
        raise ValueError(f"limit must be between 1 and {_MAX_PAGE}")
    # A string such as "false" is truthy and would return internal notes.
    if not isinstance(include_internal, bool):
        raise TypeError("include_internal must be True or False")
    statement = select(ProjectComment).where(
        ProjectComment.tenant_id == tenant_id,
        ProjectComment.project_id == project_id,
        ProjectComment.task_id.is_(None)
        if task_id is None
        else ProjectComment.task_id == task_id,
    )
    if not include_internal:
        statement = statement.where(ProjectComment.is_internal.is_(False))
    if after is not None:
        statement = statement.where(
            tuple_(ProjectComment.created_at, ProjectComment.id)
            > tuple_(
                literal(after.created_at, ProjectComment.created_at.type),
                literal(after.id, ProjectComment.id.type),
            )
        )
    rows = db.scalars(
        statement.order_by(ProjectComment.created_at, ProjectComment.id).limit(
            limit + 1
        )
    ).all()
    page = rows[:limit]
    items = tuple(_comment_record(row) for row in page)
    next_after = (
        CommentPosition(created_at=items[-1].created_at, id=items[-1].id)
        if len(rows) > limit
        else None
    )
    return CommentPage(items=items, next_after=next_after)


#: The presses of the staff list on a step: (from, to).
_LIST_STEPS: dict[str, tuple[str, str]] = {
    "done": ("review", "done"),
    "send_back": ("review", "todo"),
    "reopen": ("done", "todo"),
}
#: The declared step each press of such a list is.
_LIST_CODES = {"done": "done", "send_back": "send_back", "reopen": "reopen"}


def work_list_step(
    db: Session,
    *,
    tenant_id: UUID,
    task_id: UUID,
    code: str,
    reason: str,
    now: datetime,
    actor_id: str,
    check: Callable[[ProjectTask], str | None],
) -> str | None:
    """One step of a list worked by who may for that list, not by the task's
    own right. ``check`` is asked with the step held. Returns why not, or None
    when it is done; the same refusals and effects as the task's own step."""
    # imported here: the manifest stands on this package
    from dotmac_projects.manifest import module

    task: ProjectTask = _task_scope(db, tenant_id, task_id)[1]
    if refused := check(task):
        return refused
    source, target = _LIST_STEPS[code]
    if task.status != source:
        return NOT_WAITING
    if code == "done" and (why := unfinished(db, task)):
        return why
    if code == "reopen" and (why := finished_project(db, task)):
        return why
    with acting(db, module, ProjectTask, _LIST_CODES[code], cause="staff_list"):
        task.status = target
        if code == "send_back":
            task.sent_back_because = reason[:400]
        else:
            task.completed_at = now if code == "done" else None
    if code == "done":
        say_installed(db, task)
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action=f"projects.task.{code}",
        entity_type=record_type(ProjectTask.__table__),
        entity_id=str(task.id),
        details={"road": "staff_list"} | ({"reason": reason} if reason else {}),
    )
    return None


__all__ = [
    "CommentAlreadyWithdrawn",
    "CommentNotFound",
    "CommentPermissionDenied",
    "ProjectNotFound",
    "add_comment",
    "cancel_rest",
    "create_project",
    "create_task",
    "create_template",
    "instantiate_template",
    "list_comments",
    "replace_task_assignees",
    "replace_task_dependencies",
    "transition_project_status",
    "transition_task_status",
    "withdraw_comment",
    "work_list_step",
]
