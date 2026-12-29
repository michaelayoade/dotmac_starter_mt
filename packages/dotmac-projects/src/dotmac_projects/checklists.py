"""Composed beside the staff directory and projects: what is to be done when
somebody joins or leaves is a project made from the template the company names,
so it is ordinary tasks. The manager leads it; a template step with nobody named
goes to the leader. No company template named: nothing is made."""

from __future__ import annotations

import logging
from datetime import date, datetime, time
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import Contribution, active_contributions
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import (
    LocalizedText,
)
from dotmac_people import (
    DETAILS_MISSING,
    HANDOVER,
    HOURLY_WORK,
    STAFF_LISTS,
    STEP_PAPERS,
    TASK_OVERDUE,
    DetailsMissing,
    HandoverSource,
    HourlyWork,
    StaffList,
    StepPapers,
    WorkRefused,
    days_said,
    manager_to_ask,
    staff_of,
    staff_record,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import (
    TASK_DOCUMENTS_POINT,
    TASK_FILE_READERS_POINT,
    Priority,
    ProjectStatus,
    TaskCreate,
    TaskDocuments,
    TaskFileReaders,
    TaskStatus,
)
from dotmac_projects.lifecycle import ProjectLifecycleError
from dotmac_projects.models import (
    Project,
    ProjectTask,
    ProjectTemplate,
    ProjectTemplateTask,
)
from dotmac_projects.service import (
    ProjectNotFound,
    cancel_rest,
    create_task,
    hand_project,
    hand_task,
    instantiate_template,
)
from dotmac_projects.steps import document_missing

_log = logging.getLogger(__name__)

DOMAIN: Final = SettingDomain("people_lists")


def _template(key: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.string,
        default="",
        label=label,
        description=label,
    )


JOINING_LIST: Final = _template(
    "joining_list_template", "Project template for somebody joining (code)"
)
LEAVING_LIST: Final = _template(
    "leaving_list_template", "Project template for somebody leaving (code)"
)
WORK_MAILBOX: Final = SettingSpec(
    domain=DOMAIN,
    key="work_mailbox_line",
    value_type=SettingValueType.boolean,
    default=True,
    label="The lists ask for the work mailbox",
    description="Joining asks that it is made, leaving that it is closed.",
)
JOINER_STEPS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="joining_list_own_steps",
    value_type=SettingValueType.string,
    default="",
    label="Joining list: steps the new person does (step keys, commas)",
    description="They hold these tasks and see them as their own",
)
OVERDUE_DAYS: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="task_overdue_days",
    value_type=SettingValueType.string,
    default="1,7",
    label="Overdue joining or leaving task: days after (commas; empty is never)",
    description="Who holds the task is reminded this many days after its date",
)
register_specs([JOINING_LIST, LEAVING_LIST, WORK_MAILBOX, OVERDUE_DAYS, JOINER_STEPS])


def remind_overdue(db: Session, tenant_id: UUID, now: datetime) -> None:
    """An open task of a list about a member of staff, past its date: who holds
    it is told, once for each step of the days reached."""
    steps = days_said(str(resolve(db, OVERDUE_DAYS, tenant_id=tenant_id) or ""))
    if not steps:
        return
    rows = db.execute(
        select(ProjectTask, Project.about_id)
        .join(Project, Project.id == ProjectTask.project_id)
        .where(
            ProjectTask.tenant_id == tenant_id,
            ProjectTask.assignee_id.is_not(None),
            ProjectTask.due_at.is_not(None),
            ProjectTask.due_at < now,
            ProjectTask.status.not_in(
                (TaskStatus.DONE.value, TaskStatus.CANCELED.value)
            ),
            Project.about_id.is_not(None),
        )
    ).all()
    for task, about in rows:
        employee = staff_of(db, tenant_id, about)
        if employee is None:
            continue
        late = (
            company_day(db, tenant_id, now) - company_day(db, tenant_id, task.due_at)
        ).days
        reached = [after for after in steps if after <= late]
        if not reached:
            continue
        raise_notice(
            db,
            tenant_id,
            TASK_OVERDUE.code,
            key=f"{TASK_OVERDUE.code}:{task.id}:"
            f"{company_day(db, tenant_id, task.due_at)}:{max(reached)}",
            values={
                "name": employee.employee_name,
                "day": f"{company_day(db, tenant_id, task.due_at):%-d %B}",
                "what": task.title,
            },
            audiences={"person": [task.assignee_id]},
            now=now,
        )


_TITLE: Final = LocalizedText("people_lists.settings", "Joining and leaving")

#: (title, what to do) of the mailbox line, ticked by a person.
_MAILBOX: Final = {
    "joining": (
        "Work mailbox made",
        "Then keep the address with Confirm work e-mail on the staff record.",
    ),
    "leaving": (
        "Work mailbox closed",
        "Close it at the mail provider on or after the last day.",
    ),
}

_NAMED: Final = {
    "joining": (JOINING_LIST, "Joining"),
    "leaving": (LEAVING_LIST, "Leaving"),
}


def start(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    employee_id: UUID,
    what: str,
    first_day: date,
) -> None:
    setting, title = _NAMED[what]
    code = str(resolve(db, setting, tenant_id=tenant_id) or "").strip()
    if not code:
        return
    template = db.scalar(
        select(ProjectTemplate).where(
            ProjectTemplate.tenant_id == tenant_id,
            ProjectTemplate.code == code,
            ProjectTemplate.is_active.is_(True),
        )
    )
    if template is None:
        raise WorkRefused(f"The {title.lower()} list template {code} is not there.")
    employee = staff_record(db, employee_id)
    if employee is None or employee.tenant_id != tenant_id:
        raise WorkRefused("This person is not on the staff.")
    begins = datetime.combine(first_day, time(), company_zone(db, tenant_id))
    project = Project(
        tenant_id=tenant_id,
        code=f"{what}-{uuid4().hex[:12]}",
        name=f"{title}: {employee.employee_name}"[:200],
        status=ProjectStatus.PLANNED.value,
        priority=Priority.NORMAL.value,
        starts_at=begins,
        about_id=employee.party_id,
        # who the list is about never leads it
        owner_id=manager_to_ask(db, tenant_id, employee.party_id)
        or (template.owner_id if template.owner_id != employee.party_id else None),
        template_id=template.id,
        created_by_id=actor,
        is_active=True,
    )
    db.add(project)
    db.flush()
    try:
        tasks = instantiate_template(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            template_id=template.id,
            starts_at=begins,
        )
    except (ProjectNotFound, ProjectLifecycleError) as refused:
        _log.info("%s list template %s not used: %s", what, code, refused)
        said = getattr(refused, "said", "")
        raise WorkRefused(
            said
            or f"The {title.lower()} list template {code} can't be used. "
            "Change the template."
        ) from None
    if what == "joining":
        _give_joiner(db, tenant_id, employee.party_id, tasks)
    if resolve(db, WORK_MAILBOX, tenant_id=tenant_id):
        said, how = _MAILBOX[what]
        line = create_task(
            db,
            tenant_id=tenant_id,
            command=TaskCreate(
                project_id=project.id,
                title=said,
                description=how,
                due_at=begins,
                created_by_id=actor,
            ),
        )
        line.assignee_id = project.owner_id
        db.flush()


def _give_joiner(
    db: Session, tenant_id: UUID, joiner: UUID, tasks: tuple[ProjectTask, ...]
) -> None:
    """The steps the company names as the new person's own are theirs: the
    template can't name somebody who is not known yet."""
    said = str(resolve(db, JOINER_STEPS, tenant_id=tenant_id) or "")
    keys = {key.strip() for key in said.split(",") if key.strip()}
    if not keys:
        return
    theirs = set(
        db.scalars(
            select(ProjectTemplateTask.id).where(
                ProjectTemplateTask.tenant_id == tenant_id,
                ProjectTemplateTask.id.in_([t.template_task_id for t in tasks]),
                ProjectTemplateTask.key.in_(keys),
            )
        )
    )
    for task in tasks:
        if task.template_task_id in theirs:
            task.assignee_id = joiner
            task.given_because = None
    db.flush()


def stop(
    db: Session, tenant_id: UUID, employee_id: UUID, what: str = "leaving"
) -> None:
    """Cancel what is left of that list; what was done stays done."""
    employee = staff_record(db, employee_id)
    if employee is None or employee.tenant_id != tenant_id:
        return
    for project in db.scalars(
        select(Project).where(
            Project.tenant_id == tenant_id,
            Project.about_id == employee.party_id,
            Project.code.startswith(f"{what}-"),
            Project.status.not_in(
                (ProjectStatus.COMPLETED.value, ProjectStatus.CANCELED.value)
            ),
        )
    ):
        cancel_rest(db, project)
    db.flush()


def documents_missing(ctx: Any, person: UUID) -> list[tuple[str, str]]:
    """What the person's own open tasks still ask a document for. Handing it in
    ticks it; sent back, it shows again with the reason. Tasks about them that
    somebody else does are not theirs to read."""
    db, tenant_id = ctx.db, ctx.tenant_id
    tasks = db.scalars(
        select(ProjectTask)
        .join(Project, Project.id == ProjectTask.project_id)
        .where(
            ProjectTask.tenant_id == tenant_id,
            Project.about_id == person,
            ProjectTask.assignee_id == person,
            ProjectTask.document.is_not(None),
            ProjectTask.document_optional.is_(False),
            ProjectTask.status.not_in(
                (
                    TaskStatus.REVIEW.value,
                    TaskStatus.DONE.value,
                    TaskStatus.CANCELED.value,
                )
            ),
        )
        .order_by(ProjectTask.document)
    )
    found = []
    for task in tasks:
        if task.sent_back_because:
            said = f"sent back: {task.sent_back_because}"
        elif document_missing(db, task):
            said = "not given"
        else:
            said = "added, not handed in"
        found.append((str(task.document), said))
    return found


def _step_papers(
    db: Session, tenant_id: UUID, employee_id: UUID
) -> list[tuple[str, UUID, UUID, str, str, datetime]]:
    """``(record type, task, file, step, file name, when)`` of the papers in a
    person's joining and leaving steps. The page asks who may see them."""
    employee = staff_record(db, employee_id)
    if employee is None or employee.tenant_id != tenant_id:
        return []
    tasks = db.scalars(
        select(ProjectTask)
        .join(Project, Project.id == ProjectTask.project_id)
        .where(
            ProjectTask.tenant_id == tenant_id,
            Project.about_id == employee.party_id,
            or_(
                Project.code.startswith("joining-"), Project.code.startswith("leaving-")
            ),
            ProjectTask.document.is_not(None),
        )
        .order_by(ProjectTask.title)
    )
    return [
        (record_type, task.id, file_id, task.title, name, when)
        for task in tasks
        for documents in active_contributions(TASK_DOCUMENTS_POINT)
        if isinstance(documents, TaskDocuments) and documents.listed is not None
        for record_type, file_id, name, when in documents.listed(db, tenant_id, task.id)
    ]


def _about_staff(db: Session, tenant_id: UUID, task_id: UUID) -> frozenset[UUID] | None:
    """For a task about a member of staff: who reads its files without the
    right. That is them only where the task is theirs; a reference written
    about them on somebody else's task is not for them."""
    found = db.execute(
        select(Project.about_id, ProjectTask.assignee_id)
        .join(ProjectTask, ProjectTask.project_id == Project.id)
        .where(ProjectTask.tenant_id == tenant_id, ProjectTask.id == task_id)
    ).first()
    about = None if found is None else found.about_id
    if about is None or staff_of(db, tenant_id, about) is None:
        return None
    return frozenset({about}) if found.assignee_id == about else frozenset()


_GONE = LocalizedText("people.handover.gone", "This is not theirs any more")


def _open_tasks(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    """Their open tasks, but not those about themselves: the leaver hands in
    their own laptop and papers."""
    rows = db.scalars(
        select(ProjectTask)
        .outerjoin(Project, Project.id == ProjectTask.project_id)
        .where(
            ProjectTask.tenant_id == tenant_id,
            ProjectTask.assignee_id == person,
            ProjectTask.status.not_in(
                (TaskStatus.DONE.value, TaskStatus.CANCELED.value)
            ),
            or_(Project.about_id.is_(None), Project.about_id != person),
        )
        .order_by(ProjectTask.title)
    )
    return [(str(row.id), row.title) for row in rows]


def _led(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    rows = db.scalars(
        select(Project)
        .where(
            Project.tenant_id == tenant_id,
            Project.owner_id == person,
            Project.is_active.is_(True),
            Project.status.not_in(
                (ProjectStatus.COMPLETED.value, ProjectStatus.CANCELED.value)
            ),
        )
        .order_by(Project.name)
    )
    return [(str(row.id), row.name) for row in rows]


def _give_task(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    if not hand_task(
        ctx.db, tenant_id=ctx.tenant_id, task_id=UUID(key), holder=holder, to=to
    ):
        raise ActionRefused(_GONE)


def _give_project(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    if not hand_project(
        ctx.db, tenant_id=ctx.tenant_id, project_id=UUID(key), holder=holder, to=to
    ):
        raise ActionRefused(_GONE)


module = ModuleManifest(
    code="people_lists",
    version="0.4.0",
    dependencies=("people", "projects"),
    contributions=(
        Contribution(STAFF_LISTS, StaffList("projects", start, stop)),
        Contribution(
            HANDOVER,
            HandoverSource(
                "task", "Open task", "projects.task.change", _open_tasks, _give_task
            ),
        ),
        Contribution(
            HANDOVER,
            HandoverSource(
                "project",
                "Project they lead",
                "projects.project.change",
                _led,
                _give_project,
            ),
        ),
        # identity papers: the person, and who reads staff's private details
        Contribution(
            TASK_FILE_READERS_POINT,
            TaskFileReaders("people", "people.private.read", _about_staff),
        ),
        Contribution(DETAILS_MISSING, DetailsMissing("projects", documents_missing)),
        # HR's list of the steps, and their papers on the staff record
        Contribution(STEP_PAPERS, StepPapers("projects", _step_papers)),
        Contribution(HOURLY_WORK, HourlyWork("overdue_tasks", remind_overdue)),
    ),
    setting_domains=(str(DOMAIN),),
    settings_pages=(
        SettingsPageSpec(
            code="people_lists.templates",
            title=_TITLE,
            group="people",
            fields=(
                SettingsField(str(DOMAIN), JOINING_LIST.key, "text", section="lists"),
                SettingsField(str(DOMAIN), LEAVING_LIST.key, "text", section="lists"),
                SettingsField(str(DOMAIN), WORK_MAILBOX.key, "switch", section="lists"),
                SettingsField(str(DOMAIN), OVERDUE_DAYS.key, "text", section="lists"),
                SettingsField(str(DOMAIN), JOINER_STEPS.key, "text", section="lists"),
            ),
            sections=(SettingsSection("lists", _TITLE),),
            read="people.leave_type.read",
            manage="people.leave_type.change",
        ),
    ),
)

__all__ = ["module", "start"]
