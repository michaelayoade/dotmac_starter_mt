"""Typed, persistence-neutral values for projects and tasks."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from sqlalchemy.orm import Session


class ProjectStatus(StrEnum):
    OPEN = "open"
    PLANNED = "planned"
    ACTIVE = "active"
    ON_HOLD = "on_hold"
    COMPLETED = "completed"
    CANCELED = "canceled"


class TaskStatus(StrEnum):
    BACKLOG = "backlog"
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    REVIEW = "review"
    DONE = "done"
    CANCELED = "canceled"


class Doer(StrEnum):
    """Who does a template step."""

    NAMED = "named"
    ROLE = "role"
    MANAGER = "manager"
    PERSON = "person"


#: Where the files of tasks are asked about; nothing contributed: none.
TASK_DOCUMENTS_POINT = "projects.task_documents"
#: Who knows the visits steps ask for. Its entry says
#: ``finished_at(db, tenant_id, visit_id)``: when the visit is finished as it
#: stands now, or ``None``.
VISITS_POINT = "projects.visits"
TASK_FILE_READERS_POINT = "projects.task_file_readers"
#: Who knows the last working day a leaving list is about. Its entry says
#: ``days(db, tenant_id, viewer, project_ids)``: ``{project id: day}`` for the
#: lists whose day this person may read.
LEAVING_DAY_POINT = "projects.leaving_day"


@dataclass(frozen=True)
class TaskDocuments:
    """``held(db, tenant_id, task_id)``: whether the task holds a file.
    ``listed``: its files as ``(record type, file id, name, when)``, for a page
    that already asked the right to open them."""

    code: str
    held: Callable[[Session, UUID, UUID], bool]
    listed: (
        Callable[[Session, UUID, UUID], Sequence[tuple[str, UUID, str, datetime]]]
        | None
    ) = None


@dataclass(frozen=True)
class TaskFileReaders:
    """A module's own rule for the files of some tasks. ``about(db, tenant_id,
    task_id)`` answers the people the files are about, or ``None`` for a task
    that is not this module's. Where it answers, only they and the holders of
    ``right`` read the files, whatever else they may see of the task."""

    code: str
    right: str
    about: Callable[[Session, UUID, UUID], frozenset[UUID] | None]


class Priority(StrEnum):
    LOWER = "lower"
    LOW = "low"
    MEDIUM = "medium"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"
    CRITICAL = "critical"


class DependencyType(StrEnum):
    FINISH_TO_START = "finish_to_start"
    START_TO_START = "start_to_start"
    FINISH_TO_FINISH = "finish_to_finish"
    START_TO_FINISH = "start_to_finish"


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    id: UUID
    project_id: UUID | None
    status: TaskStatus
    active: bool = True


@dataclass(frozen=True, slots=True)
class DependencySpec:
    depends_on_task_id: UUID
    dependency_type: DependencyType = DependencyType.FINISH_TO_START
    lag_days: int = 0


@dataclass(frozen=True, slots=True)
class TemplateTask:
    key: str
    title: str
    effort_hours: int = 0
    sort_order: int = 0
    description: str | None = None
    status: TaskStatus = TaskStatus.TODO
    priority: Priority = Priority.NORMAL
    #: Calendar days; 0: the hours say how long.
    days: int = 0

    def __post_init__(self) -> None:
        if not self.key.strip():
            raise ValueError("template task key must not be blank")
        if not self.title.strip():
            raise ValueError("template task title must not be blank")
        if self.effort_hours < 0:
            raise ValueError("template task effort_hours must be non-negative")


@dataclass(frozen=True, slots=True)
class TemplateDependency:
    task_key: str
    depends_on_key: str
    dependency_type: DependencyType = DependencyType.FINISH_TO_START
    lag_days: int = 0


@dataclass(frozen=True, slots=True)
class ScheduledTask:
    key: str
    starts_at: datetime
    due_at: datetime


@dataclass(frozen=True, slots=True)
class ProjectCreate:
    code: str
    name: str
    description: str | None = None
    status: ProjectStatus = ProjectStatus.PLANNED
    priority: Priority = Priority.NORMAL
    starts_at: datetime | None = None
    due_at: datetime | None = None
    created_by_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class TaskCreate:
    #: None: a task of its own.
    project_id: UUID | None
    title: str
    description: str | None = None
    parent_task_id: UUID | None = None
    status: TaskStatus = TaskStatus.TODO
    priority: Priority = Priority.NORMAL
    effort_hours: int = 0
    starts_at: datetime | None = None
    due_at: datetime | None = None
    created_by_id: UUID | None = None
    #: ``(record kind, id)`` of what the task is about.
    about: tuple[str, UUID] | None = None
    #: Whose it is to do.
    assignee_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class TemplateDefinition:
    code: str
    name: str
    tasks: tuple[TemplateTask, ...]
    dependencies: tuple[TemplateDependency, ...] = ()
    description: str | None = None


COMMENT_ERASE_PERMISSION = "projects.comment.erase"


class ActorPermissionReader(Protocol):
    """Adapter the adopting product wires over its own permission decision.

    The module records an actor and cannot itself attest who holds a permission,
    so erasing a comment's text asks the wired reader whether the actor holds
    ``COMMENT_ERASE_PERMISSION``.  With no reader wired the command refuses.
    ``holds`` authorizes the actor the CALLER names; it does not authenticate the
    caller.  The product must guard the route with the same code, pass the
    authenticated party as ``actor_ref`` and never a value from the request.
    """

    def holds(self, *, tenant_id: UUID, actor_ref: str, code: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class CommentCreate:
    """A new comment.  ``is_internal`` and ``author_id`` have no default.

    ``task_id`` empty means a comment on the project itself.  ``body`` is kept
    out of ``repr`` so the text never reaches a log through a traceback.
    """

    project_id: UUID | None
    body: str = field(repr=False)
    is_internal: bool
    author_id: UUID | None
    task_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CommentPosition:
    """Where a page stopped: pass it as ``after`` to read the next page."""

    created_at: datetime
    id: UUID


@dataclass(frozen=True, slots=True)
class CommentRecord:
    """A comment as read back.  ``body`` is None once withdrawn or erased."""

    id: UUID
    tenant_id: UUID
    project_id: UUID | None
    task_id: UUID | None
    body: str | None = field(repr=False)
    is_internal: bool
    author_id: UUID | None
    created_at: datetime
    updated_at: datetime
    withdrawn_at: datetime | None
    withdrawn_by_id: UUID | None


@dataclass(frozen=True, slots=True)
class CommentPage:
    items: tuple[CommentRecord, ...]
    next_after: CommentPosition | None


__all__ = [
    "COMMENT_ERASE_PERMISSION",
    "LEAVING_DAY_POINT",
    "TASK_DOCUMENTS_POINT",
    "TASK_FILE_READERS_POINT",
    "ActorPermissionReader",
    "CommentCreate",
    "CommentPage",
    "CommentPosition",
    "CommentRecord",
    "DependencySpec",
    "DependencyType",
    "Doer",
    "Priority",
    "ProjectCreate",
    "ProjectStatus",
    "ScheduledTask",
    "TaskCreate",
    "TaskDocuments",
    "TaskFileReaders",
    "TaskSnapshot",
    "TaskStatus",
    "TemplateDefinition",
    "TemplateDependency",
    "TemplateTask",
]


class MilestoneStatus(StrEnum):
    OPEN = "open"
    ACHIEVED = "achieved"
    MISSED = "missed"
    CANCELED = "canceled"


class PaperSort(StrEnum):
    """What a contractor hands in on a project."""

    ROUTE_REVISION = "route_revision"
    AS_BUILT = "as_built"
    CLOSE_OUT = "close_out"


class PaperStatus(StrEnum):
    HANDED_IN = "handed_in"
    ACCEPTED = "accepted"
    SENT_BACK = "sent_back"


class TimeStatus(StrEnum):
    RECORDED = "recorded"
    APPROVED = "approved"
    RETURNED = "returned"


#: A task made from a template step that asks for a visit: ids and its title.
VISIT_ASKED_EVENT = "projects.task.visit_asked.v1"
#: A step marked "finishing this starts the service" is done: the sold line that
#: gets its service. Ids only.
INSTALLED_EVENT = "projects.installation.ready.v1"
#: Who may see what the hours of a project cost: pay can be read off it.
HOURS_COST_PERMISSION = "projects.hours_cost.read"

#: Where a module says what a project has cost. An entry's ``target`` has
#: ``label``, the right ``right`` that may see it, and
#: ``totals(ctx, project_id) -> [(currency, Decimal)]``.
COSTS_POINT = "projects.costs"
#: ``why_not(db, tenant_id, party_id) -> str | None``: whoever may bar a supplier
#: says why they are not newly chosen as contractor.
CONTRACTOR_BAR_POINT = "projects.contractor_bar"
