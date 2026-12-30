"""Making a project or a task, and who sees a task."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions, partner
from dotmac_kernel.dataset_query import company_today, computed, for_company
from dotmac_kernel.datasets import ColumnType, Use, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_files import withdraw_marks
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER
from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy import ColumnElement, and_, func, not_, or_, select, true, update
from sqlalchemy.orm import Session

from dotmac_projects.contracts import (
    CONTRACTOR_BAR_POINT,
    LEAVING_DAY_POINT,
    TASK_FILE_READERS_POINT,
    DependencySpec,
    DependencyType,
    Priority,
    ProjectStatus,
    TaskCreate,
    TaskFileReaders,
    TaskStatus,
    TimeStatus,
)
from dotmac_projects.definitions import (
    TIME_READ,
    JobPaper,
    Milestone,
    ProjectType,
    TimeEntry,
)
from dotmac_projects.lifecycle import ProjectLifecycleError, said_to_person
from dotmac_projects.models import (
    Project,
    ProjectMember,
    ProjectTask,
    ProjectTaskAssignee,
    ProjectTaskDependency,
    ProjectTemplate,
)
from dotmac_projects.service import (
    ProjectNotFound,
    add_task_dependency,
    create_task,
    instantiate_template,
)

_GONE: Final = "The record is not there."
_CHECK: Final = "Check what was entered."


def _still_member() -> ColumnElement[bool]:
    """A person who left (today or earlier) sees nothing through it any more.
    The day is the company's, filled by whoever runs the statement: a list, or
    `for_company` for one run here."""
    return or_(ProjectMember.left_on.is_(None), ProjectMember.left_on > company_today())


def own_tasks(viewer: Viewer) -> ColumnElement[bool]:
    """Without the right to read projects: the tasks given to the person, and
    those of projects they are a member or the lead of."""
    me = viewer.person_id
    return or_(
        ProjectTask.assignee_id == me,
        ProjectTask.id.in_(
            select(ProjectTaskAssignee.task_id).where(
                ProjectTaskAssignee.assignee_id == me
            )
        ),
        ProjectTask.project_id.in_(
            select(ProjectMember.project_id).where(
                ProjectMember.person_id == me, _still_member()
            )
        ),
        ProjectTask.project_id.in_(select(Project.id).where(Project.owner_id == me)),
    )


#: Who orders an ending reads every leaving list.
END_RIGHT: Final = "people.employee.end"
#: How the list of somebody leaving is coded (``checklists.start``).
_LEAVING: Final = "leaving-"


def private_projects() -> ColumnElement[bool]:
    """The projects that are somebody's private list, by the mark the list was
    made with and never by its name: a leaving list about a person. Nothing
    about one is told to another application (D-1698)."""
    return and_(Project.code.startswith(_LEAVING), Project.about_id.is_not(None))


def _open_project(viewer: Viewer) -> ColumnElement[bool]:
    """The projects no list about a leaver hides from this person: every other
    one, and a leaving list only for its lead, its members and who holds a task
    in it. The list is made the day an ending is ordered and names the person,
    so the right to read projects is not enough (D-1694)."""
    me = viewer.person_id
    member = select(ProjectMember.project_id).where(
        ProjectMember.person_id == me, _still_member()
    )
    holds = select(ProjectTask.project_id).where(
        ProjectTask.project_id.is_not(None),
        ProjectTask.is_active.is_(True),
        or_(
            ProjectTask.assignee_id == me,
            ProjectTask.id.in_(
                select(ProjectTaskAssignee.task_id)
                .where(ProjectTaskAssignee.assignee_id == me)
                .correlate(None)
            ),
        ),
    )
    return or_(
        ~private_projects(),
        Project.owner_id == me,
        Project.id.in_(member.correlate(None)),
        Project.id.in_(holds.correlate(None)),
    )


def _kept_lists(viewer: Viewer) -> Any:
    return select(Project.id).where(~_open_project(viewer)).correlate(None)


def seen_projects(viewer: Viewer) -> ColumnElement[bool]:
    """``barred=`` of projects. No right to projects lifts it."""
    return true() if viewer.holds(END_RIGHT) else _open_project(viewer)


def seen_tasks(viewer: Viewer) -> ColumnElement[bool]:
    """``barred=`` of tasks: those of a kept list go with their list."""
    if viewer.holds(END_RIGHT):
        return true()
    return or_(
        ProjectTask.project_id.is_(None),
        ProjectTask.project_id.not_in(_kept_lists(viewer)),
    )


def seen_time(viewer: Viewer) -> ColumnElement[bool]:
    """``barred=`` of hours. One's own stay in sight."""
    if viewer.holds(END_RIGHT):
        return true()
    return or_(
        TimeEntry.person_id == viewer.person_id,
        TimeEntry.project_id.not_in(_kept_lists(viewer)),
    )


def seen_dependencies(viewer: Viewer) -> ColumnElement[bool]:
    """``barred=`` of what waits on what: its tasks are of one project."""
    if viewer.holds(END_RIGHT):
        return true()
    kept = select(ProjectTask.id).where(ProjectTask.project_id.in_(_kept_lists(viewer)))
    return ProjectTaskDependency.task_id.not_in(kept.correlate(None))


def member_projects(
    db: Session, tenant_id: UUID, person_id: UUID, ids: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    """``(id, name)`` of the projects a person is a member or the lead of, and
    nothing else about them: what they may name on a claim or the like without
    the right to read projects."""
    query = select(Project.id, Project.name).where(
        Project.tenant_id == tenant_id,
        Project.is_active.is_(True),
        # named on another module's record: never a private list (D-1771)
        not_(private_projects()),
        or_(
            Project.owner_id == person_id,
            Project.id.in_(
                select(ProjectMember.project_id).where(
                    ProjectMember.tenant_id == tenant_id,
                    ProjectMember.person_id == person_id,
                    _still_member(),
                )
            ),
        ),
    )
    if ids:
        query = query.where(Project.id.in_([UUID(item) for item in ids]))
    found = for_company(query.order_by(Project.name), db, tenant_id)
    return [(str(row.id), str(row.name)) for row in db.execute(found)]


def working_days(db: Session, tenant_id: UUID) -> Callable[[datetime, int], datetime]:
    """A step's days are the company calendar's working days."""
    calendar = calendar_for(db, tenant_id)

    def after(start: datetime, days: int) -> datetime:
        local = start.astimezone(calendar.zone)
        return datetime.combine(
            calendar.add_working_days(local.date(), days), local.timetz()
        )

    return after


def make_project(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The project and, from a template, its steps as tasks, in one save."""
    given = {k: v for k, v in values.items() if v not in (None, "")}
    refuse_barred_contractor(ctx, given.get("contractor_id"))
    given.setdefault("priority", Priority.NORMAL.value)
    template_id = given.get("template_id")
    if template_id is not None:
        template = ctx.db.get(ProjectTemplate, template_id)
        if template is not None:
            for name in ("owner_id", "project_type_id"):
                if name not in given and getattr(template, name) is not None:
                    given[name] = getattr(template, name)
    if not given.get("due_at"):
        due = target_due(
            ctx.db,
            ctx.tenant_id,
            given.get("project_type_id"),
            given.get("starts_at") or ctx.now,
        )
        if due is not None and due > ctx.now:  # a loaded project may be old
            given["due_at"] = due
    row = Project(
        id=record_id,
        tenant_id=ctx.tenant_id,
        status=ProjectStatus.PLANNED.value,
        is_active=True,
        **given,
    )
    ctx.db.add(row)
    ctx.db.flush()
    if template_id is not None:
        try:
            instantiate_template(
                ctx.db,
                tenant_id=ctx.tenant_id,
                project_id=row.id,
                template_id=row.template_id,  # type: ignore[arg-type]
                starts_at=row.starts_at or ctx.now,
                after=working_days(ctx.db, ctx.tenant_id),
            )
        except ProjectNotFound:
            raise NotFoundError(_GONE) from None
        except ProjectLifecycleError as refused:
            raise said_to_person(refused) from None
    return row.id


def target_due(
    db: Session, tenant_id: UUID, type_id: object, start: datetime
) -> datetime | None:
    """The day a project of this sort is due; ``None``: its sort sets none."""
    if not type_id:
        return None
    sort = db.get(ProjectType, UUID(str(type_id)))
    if sort is None or sort.tenant_id != tenant_id or not sort.days_to_finish:
        return None
    return working_days(db, tenant_id)(start, sort.days_to_finish)


def refuse_barred_contractor(ctx: ListContext, party_id: Any) -> None:
    """A contractor newly chosen, on every road: not one somebody has barred."""
    if not party_id:
        return
    for one in active_contributions(CONTRACTOR_BAR_POINT):
        partner: Any = one.target  # type: ignore[attr-defined]
        if why := partner.why_not(ctx.db, ctx.tenant_id, party_id):
            raise ConflictError(why)


def change_project(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A change of customer closes what was marked for the customer: it was
    marked for the one before. Staff mark again."""
    row = ctx.db.get(Project, record_id)
    assert row is not None  # the caller found it
    moved = (
        "customer_id" in values
        and row.customer_id is not None
        and values["customer_id"] != row.customer_id
    )
    replaced = (
        "contractor_id" in values
        and row.contractor_id is not None
        and values["contractor_id"] != row.contractor_id
    )
    if "contractor_id" in values and values["contractor_id"] != row.contractor_id:
        refuse_barred_contractor(ctx, values["contractor_id"])
    for name, value in values.items():
        setattr(row, name, value)
    if replaced:
        # what the one before handed in and attached stays staff's
        ctx.db.execute(
            update(JobPaper)
            .where(JobPaper.tenant_id == ctx.tenant_id, JobPaper.project_id == row.id)
            .values(of_former=True)
        )
        withdraw_marks(
            ctx.db,
            ctx.tenant_id,
            "projects.project",
            [row.id],
            INSTALLER,
            ctx.actor_id,
        )
    if not moved:
        return
    row.customer_sees = False
    stages = ctx.db.scalars(
        select(Milestone.id).where(
            Milestone.tenant_id == ctx.tenant_id, Milestone.project_id == row.id
        )
    ).all()
    for record_type, ids in (
        ("projects.project", [row.id]),
        ("projects.milestone", list(stages)),
    ):
        withdraw_marks(ctx.db, ctx.tenant_id, record_type, ids, CUSTOMER, ctx.actor_id)


def make_time_entry(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """Hours are written by who did them: the person is the one signed in."""
    given = {k: v for k, v in values.items() if v not in (None, "")}
    given.pop("person_id", None)
    given.setdefault("worked_on", company_day(ctx.db, ctx.tenant_id, ctx.now))
    hours = given.get("hours")
    if hours is None or not 0 < hours <= 24:
        raise BadRequestError("Give hours above zero, at most 24 in a day.")
    if task_id := given.get("task_id"):
        task = ctx.db.get(ProjectTask, task_id)
        if task is None or task.project_id != given.get("project_id"):
            raise BadRequestError("The task is not of this project.")
    row = TimeEntry(
        id=record_id,
        tenant_id=ctx.tenant_id,
        person_id=UUID(ctx.actor_id),
        status=TimeStatus.RECORDED.value,
        **given,
    )
    ctx.db.add(row)
    ctx.db.flush()
    return record_id


def own_time(viewer: Viewer) -> ColumnElement[bool]:
    """Without the right to read everyone's time: one's own."""
    return TimeEntry.person_id == viewer.person_id


def _file_readers() -> list[TaskFileReaders]:
    return [
        one
        for one in active_contributions(TASK_FILE_READERS_POINT)
        if isinstance(one, TaskFileReaders)
    ]


def file_rights() -> tuple[str, ...]:
    """The rights ``task_files_told`` asks about."""
    return tuple(one.right for one in _file_readers())


def task_files_told(
    ctx: ListContext, task_id: UUID, file_id: UUID, added: bool
) -> None:
    """A file is added to a task, or taken off, only by who reads its files: a
    module may keep them from others (D-1489). A done task keeps its papers: they
    are what says its document is there. Refused in the same save."""
    if not added:
        task = ctx.db.get(ProjectTask, task_id)
        if task is not None and task.status == TaskStatus.DONE:
            raise ConflictError("This task is done: its papers stay.")
    for one in _file_readers():
        people = one.about(ctx.db, ctx.tenant_id, task_id)
        if people is None or UUID(ctx.actor_id) in people or ctx.can(one.right):
            continue
        raise ConflictError(
            "Only who reads the files of this task adds or takes them off."
        )


def make_task(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    given = {k: v for k, v in values.items() if v not in (None, "")}
    try:
        row = create_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaskCreate(
                project_id=given.get("project_id"),
                title=str(given.get("title", "")),
                description=given.get("description"),
                parent_task_id=given.get("parent_task_id"),
                priority=Priority(given.get("priority") or Priority.NORMAL.value),
                effort_hours=int(given.get("effort_hours") or 0),
                starts_at=given.get("starts_at"),
                due_at=given.get("due_at"),
                created_by_id=UUID(ctx.actor_id),
            ),
        )
    except ValueError as refused:
        if isinstance(refused, ProjectLifecycleError):
            raise said_to_person(refused) from None
        raise BadRequestError(_CHECK) from None
    except ProjectNotFound:
        raise NotFoundError(_GONE) from None
    row.assignee_id = given.get("assignee_id")
    row.percent_done = int(given.get("percent_done") or 0)
    ctx.db.flush()
    return row.id


def approved_hours(
    db: Session, tenant_id: UUID, project_id: UUID
) -> list[tuple[UUID, date, Decimal]]:
    """``(person, day, hours)`` of a project's approved hours. Ids and hours
    only: whoever prices them does so under its own right."""
    rows = db.execute(
        select(TimeEntry.person_id, TimeEntry.worked_on, TimeEntry.hours).where(
            TimeEntry.tenant_id == tenant_id,
            TimeEntry.project_id == project_id,
            TimeEntry.status == TimeStatus.APPROVED.value,
        )
    )
    return [(row.person_id, row.worked_on, row.hours) for row in rows]


def make_dependency(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """One edge, by the form or a row of an import."""
    given = {k: v for k, v in values.items() if v not in (None, "")}
    try:
        row = add_task_dependency(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task_id=UUID(str(given["task_id"])),
            dependency=DependencySpec(
                UUID(str(given["depends_on_task_id"])),
                DependencyType(
                    given.get("dependency_type") or DependencyType.FINISH_TO_START.value
                ),
                int(given.get("lag_days") or 0),
            ),
        )
    except KeyError:
        raise BadRequestError("Choose both tasks.") from None
    except ValueError as refused:
        if isinstance(refused, ProjectLifecycleError):
            raise said_to_person(refused) from None
        raise BadRequestError(_CHECK) from None
    except ProjectNotFound:
        raise NotFoundError(_GONE) from None
    return row.id


def both_tasks_seen(viewer: Viewer) -> ColumnElement[bool]:
    """Without the right to read projects: only between two tasks one sees."""
    seen = select(ProjectTask.id).where(own_tasks(viewer))
    return and_(
        ProjectTaskDependency.task_id.in_(seen),
        ProjectTaskDependency.depends_on_task_id.in_(seen),
    )


def _progress(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, int]:
    """The part done; a finished task is all done."""
    found = db.execute(
        select(ProjectTask.id, ProjectTask.status, ProjectTask.percent_done).where(
            ProjectTask.tenant_id == scope.tenant_id, ProjectTask.id.in_(ids)
        )
    )
    return {
        key: 100 if status == TaskStatus.DONE.value else part
        for key, status, part in found
    }


def hours_said(done: Decimal, planned: int) -> str:
    """Approved hours against the tasks' estimate; without one, the hours."""
    if not planned:
        return f"{done:.2f} h" if done else ""
    part = (done * 100 / planned).quantize(Decimal(1), ROUND_HALF_UP)
    return f"{done:.2f} of {planned} h ({part}%)"


def _hours(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    done = dict(
        db.execute(
            select(TimeEntry.project_id, func.sum(TimeEntry.hours))
            .where(
                TimeEntry.tenant_id == scope.tenant_id,
                TimeEntry.project_id.in_(ids),
                TimeEntry.status == TimeStatus.APPROVED.value,
            )
            .group_by(TimeEntry.project_id)
        )
        .tuples()
        .all()
    )
    planned = dict(
        db.execute(
            select(ProjectTask.project_id, func.sum(ProjectTask.effort_hours))
            .where(
                ProjectTask.tenant_id == scope.tenant_id,
                ProjectTask.project_id.in_(ids),
                ProjectTask.is_active.is_(True),
                ProjectTask.status != TaskStatus.CANCELED.value,
            )
            .group_by(ProjectTask.project_id)
        )
        .tuples()
        .all()
    )
    return {
        key: hours_said(Decimal(done.get(key) or 0), int(planned.get(key) or 0))
        for key in ids
    }


def _project_days(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, date]:
    """The day is asked at this moment, never kept: an ending can be moved."""
    giver = partner(LEAVING_DAY_POINT)
    if giver is None:
        return {}
    return giver.days(db, scope.tenant_id, viewer, ids)


def _task_days(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, date]:
    found = db.execute(
        select(ProjectTask.id, ProjectTask.project_id).where(
            ProjectTask.tenant_id == scope.tenant_id,
            ProjectTask.id.in_(ids),
            ProjectTask.project_id.is_not(None),
        )
    ).all()
    days = _project_days(db, scope, [project for _, project in found], viewer)
    return {task: days[project] for task, project in found if project in days}


def _last_day_column(read: Any) -> Any:
    return computed(
        "last_working_day",
        "Last working day",
        read,
        type=ColumnType.DATE,
        uses=Use.PAGE,
    )


PROJECT_LAST_DAY: Final = _last_day_column(_project_days)
TASK_LAST_DAY: Final = _last_day_column(_task_days)

HOURS_USED: Final = computed("hours_used", "Hours", _hours, permission=TIME_READ)

PROGRESS: Final = computed(
    "progress", "Progress, %", _progress, type=ColumnType.INTEGER
)
