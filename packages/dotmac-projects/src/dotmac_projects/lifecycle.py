"""Project lifecycle, dependency integrity, and deterministic scheduling."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError

from dotmac_projects.contracts import (
    DependencySpec,
    DependencyType,
    ProjectStatus,
    ScheduledTask,
    TaskSnapshot,
    TaskStatus,
    TemplateDependency,
    TemplateTask,
)


class ProjectLifecycleError(ValueError):
    """Base refusal raised by the transport-neutral owner. The message is for
    the log; ``said`` is the sentence for the person who pressed, where there is
    one."""

    def __init__(self, message: str = "", *, said: str = "") -> None:
        super().__init__(message)
        self.said = said


class InvalidTransition(ProjectLifecycleError):
    """A lifecycle transition is not available from the current state."""


class StaleState(ProjectLifecycleError):
    """The caller's expected state is no longer authoritative."""


class RelationshipConflict(ProjectLifecycleError):
    """A hierarchy or dependency relation would violate aggregate integrity."""

    def __init__(
        self, message: str, *, related_ids: Iterable[UUID] = (), said: str = ""
    ) -> None:
        super().__init__(message, said=said)
        self.related_ids = tuple(related_ids)


def said_to_person(refused: ProjectLifecycleError) -> Exception:
    """What the road a person pressed raises: the sentence as a refusal, or the
    error itself, a fault for the log."""
    if not refused.said:
        return refused
    return ConflictError(refused.said, code="blocked")


CHANGED_MEANWHILE = "It was changed meanwhile. Open it again."
_BAD_TEMPLATE = "The template's steps wait for each other wrongly. Change the template."


_TERMINAL_PROJECTS = frozenset({ProjectStatus.COMPLETED, ProjectStatus.CANCELED})
_TERMINAL_TASKS = frozenset({TaskStatus.DONE, TaskStatus.CANCELED})


def transition_project(
    current: ProjectStatus,
    requested: ProjectStatus,
    *,
    expected: ProjectStatus,
) -> ProjectStatus:
    if current is not expected:
        raise StaleState(
            f"project status expected {expected.value}, found {current.value}",
            said=CHANGED_MEANWHILE,
        )
    if current is requested:
        return current
    if current in _TERMINAL_PROJECTS:
        raise InvalidTransition(
            f"terminal project status {current.value} cannot change",
            said="The project is closed, so its status can't change.",
        )
    return requested


def transition_task(
    current: TaskStatus,
    requested: TaskStatus,
    *,
    expected: TaskStatus,
    incomplete_dependency_ids: Iterable[UUID] = (),
) -> TaskStatus:
    if current is not expected:
        raise StaleState(
            f"task status expected {expected.value}, found {current.value}",
            said=CHANGED_MEANWHILE,
        )
    if current is requested:
        return current
    if current in _TERMINAL_TASKS:
        raise InvalidTransition(
            f"terminal task status {current.value} cannot change",
            said="The task is closed, so its status can't change.",
        )
    blockers = tuple(incomplete_dependency_ids)
    if requested is TaskStatus.DONE and blockers:
        raise RelationshipConflict(
            "task cannot finish before every active dependency is done",
            related_ids=blockers,
            said="Finish what this task waits for first.",
        )
    return requested


def _graph_has_cycle(edges: Mapping[UUID, Iterable[UUID]]) -> bool:
    visiting: set[UUID] = set()
    visited: set[UUID] = set()

    def visit(node: UUID) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        if any(visit(predecessor) for predecessor in edges.get(node, ())):
            return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in edges)


def validate_dependency_replacement(
    task: TaskSnapshot,
    replacements: Iterable[DependencySpec],
    *,
    tasks: Mapping[UUID, TaskSnapshot],
    existing_edges: Mapping[UUID, Iterable[UUID]],
) -> tuple[DependencySpec, ...]:
    reviewed = tuple(replacements)
    ids = tuple(item.depends_on_task_id for item in reviewed)
    if len(ids) != len(set(ids)):
        raise RelationshipConflict(
            "duplicate dependency task", said="It waits for that task already."
        )
    if task.id in ids:
        raise RelationshipConflict(
            "task cannot depend on itself", said="A task can't wait for itself."
        )
    for predecessor_id in ids:
        predecessor = tasks.get(predecessor_id)
        if predecessor is None or not predecessor.active:
            raise RelationshipConflict(
                "dependency must name an active task",
                related_ids=(predecessor_id,),
                said="Choose an open task.",
            )
        if predecessor.project_id != task.project_id:
            raise RelationshipConflict(
                "dependency tasks must belong to the same project",
                related_ids=(predecessor_id,),
                said="Choose a task of the same project.",
            )

    edges = {
        node: set(predecessors)
        for node, predecessors in existing_edges.items()
        if node != task.id
    }
    edges[task.id] = set(ids)
    if _graph_has_cycle(edges):
        raise RelationshipConflict(
            "dependency replacement would create a cycle",
            said="Tasks would then wait for each other in a circle.",
        )
    return reviewed


def _template_order(
    tasks: Mapping[str, TemplateTask],
    dependencies: tuple[TemplateDependency, ...],
) -> tuple[str, ...]:
    incoming: dict[str, set[str]] = {key: set() for key in tasks}
    dependents: dict[str, set[str]] = {key: set() for key in tasks}
    seen_edges: set[tuple[str, str]] = set()
    for dependency in dependencies:
        if dependency.task_key not in tasks or dependency.depends_on_key not in tasks:
            raise RelationshipConflict(
                "template dependency names an unknown task",
                said=_BAD_TEMPLATE,
            )
        if dependency.task_key == dependency.depends_on_key:
            raise RelationshipConflict(
                "template task cannot depend on itself",
                said=_BAD_TEMPLATE,
            )
        edge = (dependency.task_key, dependency.depends_on_key)
        if edge in seen_edges:
            raise RelationshipConflict(
                "duplicate template dependency",
                said=_BAD_TEMPLATE,
            )
        seen_edges.add(edge)
        incoming[dependency.task_key].add(dependency.depends_on_key)
        dependents[dependency.depends_on_key].add(dependency.task_key)

    ready = sorted(
        (key for key, predecessors in incoming.items() if not predecessors),
        key=lambda key: (tasks[key].sort_order, key),
    )
    ordered: list[str] = []
    while ready:
        key = ready.pop(0)
        ordered.append(key)
        for dependent in sorted(
            dependents[key], key=lambda item: (tasks[item].sort_order, item)
        ):
            incoming[dependent].discard(key)
            if (
                not incoming[dependent]
                and dependent not in ordered
                and dependent not in ready
            ):
                ready.append(dependent)
        ready.sort(key=lambda item: (tasks[item].sort_order, item))
    if len(ordered) != len(tasks):
        raise RelationshipConflict(
            "template dependency graph contains a cycle",
            said=_BAD_TEMPLATE,
        )
    return tuple(ordered)


def schedule_template(
    project_start: datetime,
    tasks: Iterable[TemplateTask],
    dependencies: Iterable[TemplateDependency],
    after: Callable[[datetime, int], datetime] | None = None,
) -> tuple[ScheduledTask, ...]:
    task_list = tuple(tasks)
    by_key = {task.key: task for task in task_list}
    if len(by_key) != len(task_list):
        raise RelationshipConflict(
            "duplicate template task key",
            said=_BAD_TEMPLATE,
        )
    dependency_list = tuple(dependencies)
    ordered = _template_order(by_key, dependency_list)
    by_target: dict[str, list[TemplateDependency]] = {}
    for dependency in dependency_list:
        by_target.setdefault(dependency.task_key, []).append(dependency)

    scheduled: dict[str, ScheduledTask] = {}
    for key in ordered:
        task = by_key[key]
        duration = (
            timedelta(days=task.days)
            if task.days
            else timedelta(hours=task.effort_hours)
        )
        constraints: list[datetime] = []
        for dependency in by_target.get(key, []):
            predecessor = scheduled[dependency.depends_on_key]
            lag = timedelta(days=dependency.lag_days)
            if dependency.dependency_type is DependencyType.FINISH_TO_START:
                constraints.append(predecessor.due_at + lag)
            elif dependency.dependency_type is DependencyType.START_TO_START:
                constraints.append(predecessor.starts_at + lag)
            elif dependency.dependency_type is DependencyType.FINISH_TO_FINISH:
                constraints.append(predecessor.due_at + lag - duration)
            else:
                constraints.append(predecessor.starts_at + lag - duration)
        starts_at = max((project_start, *constraints))
        scheduled[key] = ScheduledTask(
            key=key,
            starts_at=starts_at,
            due_at=after(starts_at, task.days)
            if after is not None and task.days
            else starts_at + duration,
        )
    return tuple(scheduled[key] for key in ordered)


__all__ = [
    "InvalidTransition",
    "ProjectLifecycleError",
    "RelationshipConflict",
    "StaleState",
    "schedule_template",
    "transition_project",
    "transition_task",
    "validate_dependency_replacement",
]
