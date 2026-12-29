"""Comments, helpers and what a task waits for, on the record's own page."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import for_company
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry, EntryLink
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import ColumnElement, select

from dotmac_projects.contracts import (
    TASK_DOCUMENTS_POINT,
    CommentCreate,
    DependencySpec,
    DependencyType,
    TaskDocuments,
    TaskStatus,
)
from dotmac_projects.definitions import PROJECT_READ, TASK_CHANGE
from dotmac_projects.lifecycle import ProjectLifecycleError, said_to_person
from dotmac_projects.models import (
    ProjectComment,
    ProjectTask,
    ProjectTaskAssignee,
    ProjectTaskDependency,
)
from dotmac_projects.records import own_tasks, seen_tasks
from dotmac_projects.service import (
    ProjectNotFound,
    add_comment,
    replace_task_assignees,
    replace_task_dependencies,
)

_TASK_READ = "projects.task.read"


def _word(code: str, text: str) -> LocalizedText:
    return LocalizedText(f"projects.{code}", text)


def _task(ctx: ListContext, task_id: UUID) -> ProjectTask:
    """The task, only when this person sees it."""
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    query = select(ProjectTask).where(
        ProjectTask.tenant_id == ctx.tenant_id,
        ProjectTask.id == task_id,
        seen_tasks(viewer),
    )
    if not ctx.can(PROJECT_READ):
        query = query.where(own_tasks(viewer))
    row = ctx.db.scalar(for_company(query, ctx.db, ctx.tenant_id))
    if row is None:
        raise NotFoundError("The record is not there.")
    return row


def _name(ctx: ListContext, person_id: UUID | None) -> str:
    party = None if person_id is None else ctx.db.get(Party, person_id)
    return "" if party is None else str(party.display_name)


def _say(
    ctx: ListContext, project_id: UUID | None, task_id: UUID | None, body: str
) -> None:
    try:
        add_comment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=CommentCreate(
                project_id=project_id,
                task_id=task_id,
                body=body,
                is_internal=True,  # staff only until a portal shows projects
                author_id=UUID(ctx.actor_id),
            ),
        )
    except ValueError as refused:
        if isinstance(refused, ProjectLifecycleError):
            raise said_to_person(refused) from None
        raise BadRequestError("Check what was written.") from None
    except ProjectNotFound:
        raise NotFoundError("The record is not there.") from None


def comment_project(
    ctx: ListContext, project_id: UUID, values: Mapping[str, Any]
) -> None:
    _say(ctx, project_id, None, str(values.get("body") or ""))


def comment_task(ctx: ListContext, task_id: UUID, values: Mapping[str, Any]) -> None:
    task = _task(ctx, task_id)
    _say(ctx, task.project_id, task.id, str(values.get("body") or ""))


def _helpers(ctx: ListContext, task: ProjectTask) -> Sequence[ProjectTaskAssignee]:
    return ctx.db.scalars(
        select(ProjectTaskAssignee).where(
            ProjectTaskAssignee.tenant_id == ctx.tenant_id,
            ProjectTaskAssignee.task_id == task.id,
        )
    ).all()


def _set_helpers(ctx: ListContext, task: ProjectTask, people: Sequence[UUID]) -> None:
    try:
        replace_task_assignees(
            ctx.db, tenant_id=ctx.tenant_id, task_id=task.id, assignee_ids=people
        )
    except ProjectNotFound:
        raise NotFoundError("The record is not there.") from None
    except ProjectLifecycleError as refused:
        raise said_to_person(refused) from None


def add_helper(ctx: ListContext, task_id: UUID, values: Mapping[str, Any]) -> None:
    task = _task(ctx, task_id)
    held = [h.assignee_id for h in _helpers(ctx, task)]
    _set_helpers(ctx, task, (*held, values["person"]))


def remove_helper(ctx: ListContext, task_id: UUID, values: Mapping[str, Any]) -> None:
    task = _task(ctx, task_id)
    held = [h.assignee_id for h in _helpers(ctx, task)]
    _set_helpers(ctx, task, [p for p in held if p != values["person"]])


def _waits(ctx: ListContext, task: ProjectTask) -> Sequence[ProjectTaskDependency]:
    return ctx.db.scalars(
        select(ProjectTaskDependency).where(
            ProjectTaskDependency.tenant_id == ctx.tenant_id,
            ProjectTaskDependency.task_id == task.id,
        )
    ).all()


def _set_waits(
    ctx: ListContext, task: ProjectTask, wanted: Sequence[DependencySpec]
) -> None:
    try:
        replace_task_dependencies(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task_id=task.id,
            expected_status=TaskStatus(task.status),
            dependencies=wanted,
        )
    except ProjectNotFound:
        raise NotFoundError("The record is not there.") from None
    except ProjectLifecycleError as refused:
        raise said_to_person(refused) from None


def _kept(row: ProjectTaskDependency) -> DependencySpec:
    return DependencySpec(
        row.depends_on_task_id, DependencyType(row.dependency_type), row.lag_days
    )


def wait_for(ctx: ListContext, task_id: UUID, values: Mapping[str, Any]) -> None:
    task = _task(ctx, task_id)
    other = _task(ctx, values["task"])
    kept = [_kept(r) for r in _waits(ctx, task)]
    _set_waits(ctx, task, (*kept, DependencySpec(other.id)))


def stop_waiting(ctx: ListContext, task_id: UUID, values: Mapping[str, Any]) -> None:
    task = _task(ctx, task_id)
    kept = [
        _kept(r) for r in _waits(ctx, task) if r.depends_on_task_id != values["task"]
    ]
    _set_waits(ctx, task, kept)


def _ask(name: str, label: str, kind: str, record: str | None = None) -> ActionField:
    return ActionField(
        name, _word(f"ask.{name}", label), kind=kind, record=record, required=True
    )


_BODY = (_ask("body", "Comment", "textarea"),)
_PERSON = (_ask("person", "Person", "record", "party"),)
_OTHER = (_ask("task", "Task", "record", "task"),)
_COMMENT = _word("comment", "Comment")

PROJECT_ACTIONS = (
    action("comment", _COMMENT, PROJECT_READ, comment_project, ask=_BODY),
)
TASK_ACTIONS = (
    action("comment", _COMMENT, _TASK_READ, comment_task, ask=_BODY),
    *(
        action(code, _word(code, label), TASK_CHANGE, command, ask=ask)
        for code, label, command, ask in (
            ("add_helper", "Add helper", add_helper, _PERSON),
            ("remove_helper", "Remove helper", remove_helper, _PERSON),
            ("wait_for", "Wait for", wait_for, _OTHER),
            ("stop_waiting", "Stop waiting", stop_waiting, _OTHER),
        )
    ),
)


def _comments(
    ctx: ListContext, where: ColumnElement[bool], *, limit: int, offset: int
) -> list[Entry]:
    rows = ctx.db.scalars(
        select(ProjectComment)
        .where(ProjectComment.tenant_id == ctx.tenant_id, where)
        .order_by(ProjectComment.created_at.desc(), ProjectComment.id)
        .limit(limit)
        .offset(offset)
    )
    return [
        Entry(
            str(row.id),
            row.created_at,
            _name(ctx, row.author_id),
            "" if row.withdrawn_at else str(row.body),
            badge="Withdrawn" if row.withdrawn_at else None,
        )
        for row in rows
    ]


def project_comments(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    where = (ProjectComment.project_id == UUID(record_id)) & (
        ProjectComment.task_id.is_(None)
    )
    return _comments(ctx, where, limit=limit, offset=offset)


def task_comments(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    task = _task(ctx, UUID(record_id))
    where = ProjectComment.task_id == task.id
    return _comments(ctx, where, limit=limit, offset=offset)


def task_people(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Helpers and the tasks this one waits for."""
    task = _task(ctx, UUID(record_id))
    lines = [
        Entry(str(h.id), h.created_at, _name(ctx, h.assignee_id), "Helps")
        for h in _helpers(ctx, task)
    ]
    for row in _waits(ctx, task):
        other = ctx.db.get(ProjectTask, row.depends_on_task_id)
        if other is not None:
            lines.append(Entry(str(row.id), row.created_at, other.title, "Waited for"))
    lines.sort(key=lambda line: line.when, reverse=True)
    return lines[offset : offset + limit]


def task_about(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """What the task is about: its kind for everybody, a link only for whoever
    may open records of that kind."""
    task = _task(ctx, UUID(str(record_id)))
    if task.about_kind is None or task.about_id is None or offset:
        return []
    return [
        Entry(
            str(task.id),
            task.created_at,
            "",
            task.about_kind.replace("_", " ").capitalize(),
            link=EntryLink(kind=task.about_kind, id=str(task.about_id)),
        )
    ]


PROJECT_SECTIONS = (
    EntriesSection(
        "comments",
        _word("comments", "Comments"),
        project_comments,
        read=PROJECT_READ,
        add="comment",
    ),
)


def task_document(
    ctx: ListContext, record_id: str, limit: int, offset: int
) -> list[Entry]:
    """That the task's document is there; never the file's name."""
    task = ctx.db.get(ProjectTask, UUID(record_id))
    if (
        offset
        or task is None
        or task.tenant_id != ctx.tenant_id
        or not task.document
        or not any(
            one.held(ctx.db, ctx.tenant_id, task.id)
            for one in active_contributions(TASK_DOCUMENTS_POINT)
            if isinstance(one, TaskDocuments)
        )
    ):
        return []
    return [Entry(str(task.id), task.updated_at, "", f"{task.document}: handed in")]


TASK_SECTIONS = (
    EntriesSection(
        "document", _word("document", "Document"), task_document, read=_TASK_READ
    ),
    EntriesSection("about", _word("about", "About"), task_about, read=_TASK_READ),
    EntriesSection(
        "comments",
        _word("comments", "Comments"),
        task_comments,
        read=_TASK_READ,
        add="comment",
    ),
    EntriesSection(
        "people",
        _word("people", "Helpers and waiting"),
        task_people,
        read=_TASK_READ,
        add=("add_helper", "remove_helper", "wait_for", "stop_waiting"),
    ),
)
