"""What the project records are: fields, statuses, actions and who sees them."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    STAFF,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    helped,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    must,
    named_by,
    none,
    path,
    quantity,
    reference,
    removed_only,
    restricted,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER
from dotmac_party import module as _party  # noqa: F401  (declares "party")
from sqlalchemy import ForeignKeyConstraint, Table, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_projects.contracts import (
    DependencyType,
    Doer,
    MilestoneStatus,
    PaperSort,
    PaperStatus,
    Priority,
    ProjectStatus,
    TaskStatus,
    TimeStatus,
)
from dotmac_projects.models import (
    SCHEMA,
    Project,
    ProjectMember,
    ProjectTask,
    ProjectTaskDependency,
    ProjectTemplate,
    ProjectTemplateTask,
)

#: Change rights. Whoever may change also reads the projects, and so sees all tasks.
PROJECT_READ = "projects.project.read"
PROJECT_CHANGE = "projects.project.change"
#: See and write the budget of whatever project one may read.
BUDGET_READ = "projects.budget.read"
TASK_CHANGE = "projects.task.change"
TIME_READ = "projects.time.read"
TYPE_READ = "projects.project_type.read"
MILESTONE_READ = "projects.milestone.read"
JOB_PAPER_READ = "projects.job_paper.read"
TIME_RECORD = "projects.time.record"
TIME_APPROVE = "projects.time.approve"

_SEEN = Use.LIST | Use.PAGE | Use.FILE | Use.API
_GIVEN = _SEEN | Use.FORM | Use.LOAD
#: Said when the record is made, and fixed from then on.
_MADE = _SEEN | Use.CREATE | Use.LOAD


def _person(label: str, uses: Use = _GIVEN) -> Any:
    return link_outside(
        "kernel", "party", label, prerequisite="party_person_catalog.v1", uses=uses
    )


def _elsewhere(label: str, of: str, kept: str, variant: bool = False) -> Any:
    """A record of a module that may be off, or on without its pages (variant)."""
    return reference(
        label,
        why=f"a record of {of}, where that module is on",
        of=of,
        kept=kept,
        of_variant=variant,
    )


def _project_steps() -> Any:
    running = tuple(
        s.value
        for s in (
            ProjectStatus.OPEN,
            ProjectStatus.PLANNED,
            ProjectStatus.ACTIVE,
            ProjectStatus.ON_HOLD,
        )
    )

    def step(
        code: str,
        label: str,
        from_states: Any,
        to: str,
        *follows: str,
        by_rule: bool = False,
        **more: Any,
    ) -> Any:
        return action(
            code,
            label,
            right=PROJECT_CHANGE,
            from_states=from_states,
            to=to,
            follows=follows,
            by_rule=by_rule,
            **more,
        )

    return steps(
        "status",
        start=ProjectStatus.PLANNED.value,
        running=running,
        # a running project is planned as it goes; a finished one is fixed.
        # The contractor hands in while it runs: "*" never reaches lines
        open={"*": running, "lines:job_paper": running},
        actions=(
            step(
                "start",
                "Start",
                ("open", "planned", "on_hold"),
                "active",
                undone_by="hold",
            ),
            lets_go(
                step(
                    "hold",
                    "Put on hold",
                    ("active",),
                    "on_hold",
                    by_rule=True,
                    undone_by="start",
                )
            ),
            step(
                "complete",
                "Complete",
                running,
                "completed",
                undone_by="reopen",
            ),
            lets_go(
                step(
                    "cancel",
                    "Cancel",
                    running,
                    "canceled",
                    "line_cancelled",
                    "list_taken_back",
                    undone_by="reopen",
                )
            ),
            step(
                "reopen",
                "Reopen",
                ("completed", "canceled"),
                "active",
                undone_by="complete",
            ),
        ),
    )


#: The statuses in which the person adds the document and hands it in.
_TO_HAND_IN = ("todo", "backlog", "blocked", "in_progress")


def _task_steps() -> Any:
    running = tuple(
        s.value for s in TaskStatus if s not in (TaskStatus.DONE, TaskStatus.CANCELED)
    )

    def step(
        code: str, label: str, from_states: Any, to: str, *follows: str, **more: Any
    ) -> Any:
        return action(
            code,
            label,
            right=TASK_CHANGE,
            from_states=from_states,
            to=to,
            follows=follows,
            **more,
        )

    return steps(
        "status",
        start=TaskStatus.TODO.value,
        running=running,
        open={"*": running},
        actions=(
            step(
                "start",
                "Start",
                ("backlog", "todo", "blocked", "review"),
                "in_progress",
                undone_by=(
                    "can't be undone, because a task started by mistake is "
                    "moved on with another step"
                ),
            ),
            step(
                "block",
                "Blocked",
                ("todo", "in_progress"),
                "blocked",
                undone_by="start",
            ),
            step(
                "review",
                "To review",
                ("in_progress",),
                "review",
                undone_by="start",
            ),
            # the person it is for, on their own task
            step(
                "hand_in",
                "Hand in",
                _TO_HAND_IN,
                "review",
                undone_by="send_back",
            ),
            # their own step of a list about them, where nothing is to be proved
            step(
                "own_done",
                "Mark my step done",
                _TO_HAND_IN,
                "done",
                undone_by="reopen",
            ),
            lets_go(
                action(
                    "send_back",
                    "Send back",
                    right=TASK_CHANGE,
                    from_states=("review",),
                    to="todo",
                    follows=("staff_list",),
                    sets=("sent_back_because",),
                    undone_by="hand_in",
                )
            ),
            step(
                "done",
                "Done",
                running,
                "done",
                "visit_done",
                "staff_list",
                undone_by="reopen",
            ),
            lets_go(
                step(
                    "cancel",
                    "Cancel",
                    running,
                    "canceled",
                    "line_cancelled",
                    "list_taken_back",
                    undone_by="reopen",
                )
            ),
            step(
                "reopen",
                "Reopen",
                ("done", "canceled"),
                "todo",
                "visit_sent_back",
                "staff_list",
                undone_by="done",
                warns=(
                    "If this step started a service, the service is already running "
                    "and charged: reopening does not stop it. Change it on the "
                    "subscription."
                ),
            ),
        ),
    )


class ProjectType(Record):
    """The sorts of project a company has."""

    __tablename__ = "project_types"
    __kind__ = kind(
        "project_type",
        "Project type",
        read=TYPE_READ,
        change=PROJECT_CHANGE,
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_project_types_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 120, uses=_GIVEN | Use.SEARCH)
    active: Mapped[bool] = flag("Active", True, uses=_SEEN, switches=True)
    #: Working days from the start by which a project of this sort is due.
    days_to_finish: Mapped[int | None] = whole(
        "Days to finish", minimum=1, maximum=3650, uses=_GIVEN
    )


for _model in (Project, ProjectTemplate):
    cast(Table, _model.__table__).append_constraint(
        ForeignKeyConstraint(
            ["tenant_id", "project_type_id"],
            [ProjectType.tenant_id, ProjectType.id],
            name=f"fk_{_model.__tablename__}_project_type_id",
        )
    )


existing(
    Project,
    kind(
        "project",
        "Project",
        read=PROJECT_READ,
        change=PROJECT_CHANGE,
        lifecycle=_project_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        same_record=("code",),
        # staff add files; an outsider sees only what is marked for them
        files=("planned", "open", "active", "on_hold", "completed"),
        # the customer reads a name written for them, so there must be one
        must=(must("customer_name", when=(("customer_sees", "is", True),)),),
        shown=(
            shown_to(
                CUSTOMER,
                # never the code or name staff wrote, a cost, hours or a person
                fields=(
                    "customer_name",
                    "status",
                    "starts_at",
                    "due_at",
                    "completed_at",
                ),
                title="customer_name",
                through=named_by(
                    "customers.customer",
                    account="id",
                    record="party_id",
                    column="customer_id",
                    while_={"status": ("new", "active", "suspended", "blocked")},
                ),
                only={
                    "customer_sees": (True,),
                    "status": ("planned", "open", "active", "on_hold", "completed"),
                },
                own_only="whether somebody who helps sees it is not decided",
            ),
            # the contractor who delivers it: no budget, cost, hours, customer
            # or person of ours; off until the company says
            shown_to(
                INSTALLER,
                account="contractor_id",
                fields=(
                    "code",
                    "name",
                    "contractor_brief",
                    "status",
                    "starts_at",
                    "due_at",
                    "completed_at",
                ),
                # their drawings, photos and test results
                attaches=("planned", "open", "active", "on_hold"),
                named="My projects",
            ),
        ),
        ends=kept("A project is completed or cancelled; it stays."),
    ),
    forms=True,
    code=text("Code", 40, uses=_MADE | Use.SEARCH),
    name=text("Name", 200, uses=_GIVEN | Use.SEARCH),
    description=text("Description", uses=_GIVEN),
    status=choice("Status", ProjectStatus, uses=_SEEN | Use.FILTER),
    priority=choice(
        "Priority", Priority, default=Priority.NORMAL, uses=_GIVEN | Use.FILTER
    ),
    owner_id=_person("Lead"),
    about_id=_person("About", _MADE),
    template_id=link("project_template", "Template", uses=_MADE),
    project_type_id=link("project_type", "Type", uses=_GIVEN | Use.FILTER),
    customer_id=_person("Customer", _GIVEN | Use.FILTER),
    customer_sees=flag(
        "Show the customer the steps and days", False, uses=_GIVEN | Use.FILTER
    ),
    customer_name=text("Name the customer sees", 200, uses=_GIVEN),
    contractor_id=_person("Contractor", _GIVEN | Use.FILTER),
    contractor_brief=helped(
        text("What the contractor is asked to do", uses=_GIVEN),
        "The contractor reads this, the code and the name. No prices and no "
        "phone numbers.",
    ),
    ticket_id=_elsewhere("Ticket", "ticketing.ticket", "ticket_name", variant=True),
    ticket_name=text("Ticket name", 240, uses=Use.LIST),
    order_id=_elsewhere("Order", "sales.order", "order_name"),
    # the list of sold projects with no customer reads it
    order_line_id=reference(
        "Order line", why="the sold line it was made for", uses=Use.FILTER
    ),
    order_cancelled_at=moment("Sales order cancelled", uses=_SEEN | Use.FILTER),
    order_name=text("Order name", 240, uses=Use.LIST),
    quote_id=_elsewhere("Quote", "sales.quote", "quote_name"),
    quote_name=text("Quote name", 240, uses=Use.LIST),
    budget_currency=restricted(currency("Currency", uses=_GIVEN), BUDGET_READ),
    budget_amount=restricted(
        amount("Budget", currency="budget_currency", uses=_GIVEN), BUDGET_READ
    ),
    starts_at=moment("Start", uses=_GIVEN | Use.FILTER),
    due_at=moment("Due", uses=_GIVEN | Use.FILTER),
    completed_at=moment("Completed", uses=_SEEN),
)
existing(
    ProjectMember,
    kind(
        "project_member",
        "Project member",
        read="projects.project_member.read",
        change="projects.project_member.change",
        lifecycle=none("belongs to its project"),
        sees=THROUGH_PARENT,
        parent="project_id",
        title="role",
        ends="left_on",
        never_from_file="It lets a person see the project.",
    ),
    forms=True,
    project_id=link("project", "Project", uses=_MADE),
    person_id=_person("Person", _MADE),
    role=text("Role", 80, uses=_GIVEN),
    left_on=day("Left on", uses=_GIVEN),
)
existing(
    ProjectTemplate,
    kind(
        "project_template",
        "Project template",
        read="projects.project_template.read",
        change="projects.project_template.change",
        lifecycle=none("switched off, not deleted"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="is_active",
        same_record=("code",),
    ),
    forms=True,
    code=text("Code", 80, uses=_MADE | Use.SEARCH),
    name=text("Name", 200, uses=_GIVEN | Use.SEARCH),
    description=text("Description", uses=_GIVEN),
    owner_id=_person("Lead"),
    project_type_id=link("project_type", "Type", uses=_GIVEN),
    sold_ref=text("Starts when this item is sold", 240, uses=_GIVEN),
)
existing(
    ProjectTemplateTask,
    kind(
        "template_step",
        "Step",
        read="projects.template_step.read",
        change="projects.template_step.change",
        lifecycle=none("part of its template"),
        sees=THROUGH_PARENT,
        parent="template_id",
        title="title",
        ends="is_active",
        never_from_file="Added on the template's page. Nobody has a file of these.",
    ),
    forms=True,
    template_id=link("project_template", "Template", uses=_MADE),
    key=text("Key", 80, uses=_MADE),
    title=text("Title", 200, uses=_GIVEN | Use.SEARCH),
    description=text("Description", uses=_GIVEN),
    status=choice("Starts as", TaskStatus, default=TaskStatus.TODO, uses=_GIVEN),
    priority=choice("Priority", Priority, default=Priority.NORMAL, uses=_GIVEN),
    sort_order=whole("Order", uses=_GIVEN),
    days=whole("Days", uses=_GIVEN),
    effort_hours=whole("Hours of work", uses=_GIVEN),
    doer=choice("Done by", Doer, default=Doer.NAMED, uses=_GIVEN),
    assignee_id=_person("For"),
    opens_visit=flag("Asks for a visit", False, uses=_GIVEN),
    starts_service=flag("Finishing this starts the service", False, uses=_GIVEN),
    doer_role=text("Role", 120, uses=_SEEN),
    document=text("Document to collect", 200, uses=_GIVEN),
    document_optional=flag("Document is optional", False, uses=_GIVEN),
)
existing(
    ProjectTask,
    kind(
        "task",
        "Task",
        read="projects.task.read",
        change=TASK_CHANGE,
        lifecycle=_task_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        # who may change the task adds files on its page, as on a comment before
        files=("backlog", "todo", "in_progress", "blocked", "review", "done"),
        shown=(
            shown_to(
                STAFF,
                account="assignee_id",
                fields=(
                    "title",
                    "description",
                    "document",
                    "status",
                    "due_at",
                    "sent_back_because",
                ),
                actions=("hand_in", "own_done"),
                attaches=_TO_HAND_IN,
                named="My tasks",
            ),
        ),
        ends=kept("A task is done or cancelled; it stays."),
    ),
    forms=True,
    title=text("Title", 200, uses=_GIVEN | Use.SEARCH),
    description=text("Description", uses=_GIVEN),
    sent_back_because=text("Why sent back", 400, uses=_SEEN),
    document=text("Document to collect", 200, uses=_SEEN),
    document_optional=flag("Document is optional", False, uses=_SEEN),
    given_because=text("Why this person", uses=_SEEN),
    project_id=link("project", "Project", uses=_MADE | Use.FILTER),
    parent_task_id=link("task", "Part of", uses=_MADE),
    assignee_id=_person("For"),
    status=choice("Status", TaskStatus, uses=_SEEN | Use.FILTER),
    priority=choice(
        "Priority", Priority, default=Priority.NORMAL, uses=_GIVEN | Use.FILTER
    ),
    effort_hours=whole("Hours of work", uses=_GIVEN),
    percent_done=whole("Done, %", minimum=0, maximum=100, uses=_GIVEN),
    starts_at=moment("Start", uses=_GIVEN | Use.FILTER),
    due_at=moment("Due", uses=_GIVEN | Use.FILTER),
    completed_at=moment("Done on", uses=_SEEN),
    starts_service=flag("Finishing this starts the service", False, uses=_GIVEN),
)


class Milestone(Record):
    """A day by which something of a project is to be reached."""

    __tablename__ = "project_milestones"
    __kind__ = kind(
        "milestone",
        "Milestone",
        read=MILESTONE_READ,
        change=PROJECT_CHANGE,
        lifecycle=steps(
            "status",
            start="open",
            running=("open",),
            actions=(
                action(
                    "achieve",
                    "Reached",
                    right=PROJECT_CHANGE,
                    from_states=("open", "missed"),
                    to="achieved",
                    sets=("reached_on",),
                    optional=("reached_on",),
                    undone_by="reopen",
                ),
                lets_go(
                    action(
                        "miss",
                        "Missed",
                        right=PROJECT_CHANGE,
                        from_states=("open",),
                        to="missed",
                        by_rule=True,
                        undone_by="reopen",
                    )
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=PROJECT_CHANGE,
                        from_states=("open", "missed"),
                        to="canceled",
                        reason=True,
                        undone_by="reopen",
                    )
                ),
                action(
                    "reopen",
                    "Reopen",
                    right=PROJECT_CHANGE,
                    from_states=("achieved", "missed", "canceled"),
                    to="open",
                    undone_by="cancel",
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="project_id",
        # the stages by their names, without the cancelled ones
        shown=(
            shown_to(
                CUSTOMER,
                fields=("name", "due_on", "reached_on", "status"),
                only={"status": ("open", "achieved", "missed")},
            ),
        ),
        ends=kept("A milestone is missed or cancelled; it stays."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    project_id: Mapped[UUID] = link("project", "Project", uses=_MADE | Use.FILTER)
    name: Mapped[str] = text("Name", 200, uses=_GIVEN | Use.SEARCH)
    due_on: Mapped[date] = day("Due", uses=_GIVEN | Use.FILTER)
    task_id: Mapped[UUID | None] = link("task", "Task", uses=_GIVEN)
    status: Mapped[str] = choice("Status", MilestoneStatus, uses=_SEEN | Use.FILTER)
    reached_on: Mapped[date | None] = day("Reached on", uses=_SEEN)


class TimeEntry(Record):
    """Hours someone worked on a project, written by that person."""

    __tablename__ = "project_time_entries"
    __kind__ = kind(
        "time_entry",
        "Time entry",
        plural="Time entries",
        read=TIME_READ,
        change=TIME_RECORD,
        lifecycle=steps(
            "status",
            start="recorded",
            running=("recorded",),
            actions=(
                action(
                    "approve",
                    "Approve",
                    right=TIME_APPROVE,
                    from_states=("recorded",),
                    to="approved",
                    decides=True,
                    undone_by="send_back",
                ),
                lets_go(
                    action(
                        "send_back",
                        "Send back",
                        right=TIME_APPROVE,
                        from_states=("recorded", "approved"),
                        to="returned",
                        reason=True,
                        decides=True,
                        undone_by="again",
                    )
                ),
                action(
                    "again",
                    "Send again",
                    right=TIME_RECORD,
                    from_states=("returned",),
                    to="recorded",
                    undone_by="send_back",
                ),
            ),
            open={"*": ("returned",)},
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="worked_on",
        ends=kept("The record of time worked."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    project_id: Mapped[UUID] = link("project", "Project", uses=_MADE | Use.FILTER)
    task_id: Mapped[UUID | None] = link("task", "Task", uses=_MADE)
    #: Always the person who wrote it; no form or import gives it.
    person_id: Mapped[UUID] = _person("Person", _SEEN | Use.FILTER)
    worked_on: Mapped[date] = day("Day", uses=_GIVEN | Use.FILTER)
    hours: Mapped[Decimal] = quantity("Hours", uses=_GIVEN)
    note: Mapped[str | None] = text("What was done", 500, uses=_GIVEN)
    status: Mapped[str] = choice("Status", TimeStatus, uses=_SEEN | Use.FILTER)
    #: The draft line these hours went into; nobody types it.
    billed_line_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    #: A person's word that no draft here will hold these hours.
    closed_note: Mapped[str | None] = text(
        "Billed elsewhere or not billed", 200, uses=_SEEN
    )


existing(
    ProjectTaskDependency,
    kind(
        "task_dependency",
        "Task dependency",
        plural="Task dependencies",
        read="projects.task_dependency.read",
        change="projects.task_dependency.change",
        lifecycle=none("between two tasks of one project"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="dependency_type",
        ends=removed_only("when the task's dependencies are set again"),
    ),
    forms=True,
    task_id=link("task", "Task", uses=_MADE | Use.FILTER),
    depends_on_task_id=link("task", "Depends on", uses=_MADE | Use.FILTER),
    dependency_type=choice(
        "How",
        DependencyType,
        default=DependencyType.FINISH_TO_START,
        uses=_GIVEN,
    ),
    lag_days=whole("Days between", uses=_GIVEN),
)


# what a merge and a retiring do with each column that may name a person
says(TimeEntry.person_id, ignored("history, kept in the name it was made in"))


#: The history line where one person handed a paper in and accepted it.
OWN_ACCEPTED = "projects.job_paper.accepted_own"


class JobPaper(Record):
    """What the contractor hands in on a project: a changed route, the line as
    built, or their word that the job is done. Each one stays; a corrected one is
    handed in as a new one. Drawings are files on the project."""

    __tablename__ = "project_job_papers"
    __kind__ = kind(
        "job_paper",
        "Contractor's paper",
        plural="Contractor's papers",
        read=JOB_PAPER_READ,
        change=PROJECT_CHANGE,
        lifecycle=steps(
            "status",
            start=PaperStatus.HANDED_IN.value,
            running=(PaperStatus.HANDED_IN.value,),
            actions=(
                action(
                    "accept",
                    "Accept",
                    right=PROJECT_CHANGE,
                    from_states=(PaperStatus.HANDED_IN.value,),
                    to=PaperStatus.ACCEPTED.value,
                    decides=True,
                    # a sentence before the press; who handed in and accepted
                    # the same paper is said in the history (D-1211)
                    warns="Accept this paper? If you handed it in yourself, "
                    "nobody may be able to tell here whether somebody else "
                    "could accept it: the history will say you accepted your own.",
                    undone_by="send_back",
                ),
                lets_go(
                    action(
                        "send_back",
                        "Send back",
                        right=PROJECT_CHANGE,
                        from_states=(
                            PaperStatus.HANDED_IN.value,
                            PaperStatus.ACCEPTED.value,
                        ),
                        to=PaperStatus.SENT_BACK.value,
                        sets=("sent_back_because",),
                        decides=True,
                        undone_by="can't be undone: a corrected one is handed in",
                    )
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="project_id",
        numbered=True,
        line="sequence",
        title="note",
        ends=kept("What a contractor handed in, and what was answered."),
        shown=(
            shown_to(
                INSTALLER,
                fields=(
                    "project_id",
                    "sequence",
                    "sort",
                    "note",
                    "route_path",
                    "status",
                    "sent_back_because",
                ),
                creates=("sort", "note", "route_path"),
                # a contractor who was replaced leaves their papers to staff
                only={"of_former": (False,)},
            ),
        ),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "project_id", "sequence", name="uq_project_job_papers_line"
        ),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = link("project", "Project", uses=_SEEN | Use.FILTER)
    handed_in_by: Mapped[UUID | None] = _person("Handed in by", _SEEN)
    sequence: Mapped[int] = whole("Number", uses=_SEEN)
    sort: Mapped[str] = choice("What it is", PaperSort, uses=_SEEN | Use.FILTER)
    note: Mapped[str] = text("What was done or changed", 1000, uses=_SEEN)
    route_path: Mapped[str | None] = path("Line on the map", uses=_SEEN)
    status: Mapped[str] = choice("Status", PaperStatus, uses=_SEEN | Use.FILTER)
    sent_back_because: Mapped[str | None] = text("Why sent back", 400, uses=_SEEN)
    #: Handed in by a contractor no longer on the project: theirs no more.
    of_former: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=False)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        TimeEntry,
        "billed_line_id",
        reference(
            "Invoice line",
            why=(
                "The invoice line that billed the hours, where invoices are held: "
                "while that line stands they are not billed again. No database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
