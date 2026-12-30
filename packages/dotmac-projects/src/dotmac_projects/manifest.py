"""Installable manifest for the tenant-only projects owner."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import LinkRef, ModulePlane
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.portal_auth import shown_only_when
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.records import RecordButton
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.waiting import WORK_POINT, WorkSource
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, LocalizedText
from dotmac_kernel.wording import audit_words
from sqlalchemy import not_

from dotmac_projects import job_papers, project_offers, project_share
from dotmac_projects.about_campaign import CampaignTasks
from dotmac_projects.build_for import BuildFor
from dotmac_projects.caught_up import InstalledSteps, OpenSteps
from dotmac_projects.contracts import (
    COMMENT_ERASE_PERMISSION,
    CONTRACTOR_BAR_POINT,
    COSTS_POINT,
    HOURS_COST_PERMISSION,
    INSTALLED_EVENT,
    LEAVING_DAY_POINT,
    TASK_DOCUMENTS_POINT,
    TASK_FILE_READERS_POINT,
    VISIT_ASKED_EVENT,
    VISITS_POINT,
    TaskDocuments,
    TaskFileReaders,
)
from dotmac_projects.conversation import (
    PROJECT_ACTIONS,
    PROJECT_SECTIONS,
    TASK_ACTIONS,
    TASK_SECTIONS,
)
from dotmac_projects.costs import MONEY_SECTION, HoursCost
from dotmac_projects.definitions import (
    BUDGET_READ,
    JOB_PAPER_READ,
    MILESTONE_READ,
    OWN_ACCEPTED,
    PROJECT_CHANGE,
    PROJECT_READ,
    TASK_CHANGE,
    TIME_APPROVE,
    TIME_READ,
    TIME_RECORD,
    TYPE_READ,
    JobPaper,
    Milestone,
    ProjectType,
    TimeEntry,
)
from dotmac_projects.finishing import marked_done_by
from dotmac_projects.found import FIND_RIGHT
from dotmac_projects.models import (
    TENANT_TABLES,
    Project,
    ProjectMember,
    ProjectTask,
    ProjectTaskDependency,
    ProjectTemplate,
    ProjectTemplateTask,
)
from dotmac_projects.own_tasks_asked import OwnTasks
from dotmac_projects.plan import PLAN
from dotmac_projects.plan import SURFACE as PLAN_SURFACE
from dotmac_projects.project_offers import ProjectOffer
from dotmac_projects.records import (
    END_RIGHT,
    HOURS_USED,
    PROGRESS,
    PROJECT_LAST_DAY,
    TASK_LAST_DAY,
    both_tasks_seen,
    change_project,
    file_rights,
    make_dependency,
    make_project,
    make_task,
    make_time_entry,
    member_projects,
    own_tasks,
    own_time,
    private_projects,
    seen_dependencies,
    seen_projects,
    seen_tasks,
    seen_time,
    task_files_told,
)
from dotmac_projects.roles import STEP_ACTIONS
from dotmac_projects.settings import (
    CONTRACTORS_SEE,
    CUSTOMERS_SEE,
    DEADLINE_DAYS,
    SHOW_SOLD,
    TELL_DEADLINES,
    VISIT_FINISHES_TASK,
)
from dotmac_projects.sold import CUSTOMER_PERSON_POINT, SALE_PERSON_POINT, SoldLines
from dotmac_projects.sold_customer import (
    ADD_CUSTOMER,
    SALE_CUSTOMER_WORDS,
    SOLD_WITHOUT_CUSTOMER,
    TABS,
)
from dotmac_projects.team_time import CATALOGUE as TEAM_TIME_COLUMNS
from dotmac_projects.team_time import LIST as TEAM_TIME
from dotmac_projects.team_time import SURFACE as TEAM_TIME_SURFACE
from dotmac_projects.time_billing import (
    AGREED_RATE,
    BILL_TIME,
    CLOSE_TIME,
    TAKE_BACK_TIME,
)

_SETTINGS = "projects.settings.manage"
_TITLE = LocalizedText("projects.settings.title", "Projects")
_SECTION = LocalizedText("projects.settings.steps", "Steps")
_PORTAL_SECTION = LocalizedText("projects.settings.portal", "Portal")
# the customer's view of a project and its stages: off until the company says
shown_only_when("projects", CUSTOMER, CUSTOMERS_SEE)
# a contractor's view of their projects, and their papers: off likewise
shown_only_when("projects", INSTALLER, CONTRACTORS_SEE)


#: Who reads the last working day on a list they have no part in.
_DAY_RIGHT = "people.last_day.read"
#: A leaving list and all of it asks who may end an employment, where People is.
_ASKS_END = rights_where_installed(END_RIGHT)


def _task_rights() -> tuple[str, ...]:
    return (*file_rights(), *rights_where_installed(END_RIGHT, _DAY_RIGHT)())


def _right(code: str, description: str, *opens: str) -> PermissionSpec:
    """Who may change something may also open its page."""
    return PermissionSpec(
        code=code, description=description, default_roles=("admin",), opens=opens
    )


module = module_manifest(
    resource(
        Project,  # type: ignore[arg-type]
        lines=(resource(JobPaper, changes=False, sent_by=job_papers.hand_in),),
        asks_rights=rights_where_installed(
            "expenses.claims.approve",
            "projects.hours_cost.read",
            "work_orders.earning.approve",
            END_RIGHT,
            _DAY_RIGHT,
            BUDGET_READ,
        ),
        barred=seen_projects,
        # a bill, a visit or an order that named a leaving list would tell
        # its readers that somebody is leaving (D-1771)
        elsewhere=not_(private_projects()),
        create=make_project,
        change=change_project,
        actions=(*PROJECT_ACTIONS, AGREED_RATE, BILL_TIME, CLOSE_TIME, ADD_CUSTOMER),
        tabs=TABS,
        saved_filters=(SOLD_WITHOUT_CUSTOMER,),
        filter_words=(SALE_CUSTOMER_WORDS,),
        sections=(MONEY_SECTION, *PROJECT_SECTIONS),
        computed=(
            HOURS_USED,
            computed("kept_by", "Kept by", project_offers.kept_by),
            PROJECT_LAST_DAY,
        ),
    ),
    resource(ProjectType),
    resource(
        ProjectOffer,
        changes=False,
        actions=project_offers.ACTIONS,
        asks_rights=rights_where_installed("projects.project.change", END_RIGHT),
    ),
    resource(Milestone, asks_rights=_ASKS_END),
    resource(
        TimeEntry,
        create=make_time_entry,
        sees_all=TIME_READ,
        own=own_time,
        barred=seen_time,
        asks_rights=_ASKS_END,
        actions=(TAKE_BACK_TIME,),
    ),
    resource(ProjectMember, asks_rights=_ASKS_END),  # type: ignore[arg-type]
    resource(ProjectTemplate),  # type: ignore[arg-type]
    resource(ProjectTemplateTask, actions=STEP_ACTIONS),  # type: ignore[arg-type]
    resource(
        ProjectTask,  # type: ignore[arg-type]
        create=make_task,
        create_writes=(ProjectTask,),
        actions=TASK_ACTIONS,
        sections=TASK_SECTIONS,
        computed=(
            PROGRESS,
            computed("done_by", "Marked done by", marked_done_by),
            TASK_LAST_DAY,
        ),
        sees_all=PROJECT_READ,
        own=own_tasks,
        barred=seen_tasks,
        files_told=task_files_told,
        asks_rights=_task_rights,
    ),
    resource(
        ProjectTaskDependency,  # type: ignore[arg-type]
        create=make_dependency,
        changes=False,
        sees_all=PROJECT_READ,
        own=both_tasks_seen,
        barred=seen_dependencies,
        asks_rights=_ASKS_END,
    ),
    web_surfaces=(PLAN_SURFACE, TEAM_TIME_SURFACE),
    lists=(TEAM_TIME,),
    column_catalogues=(TEAM_TIME_COLUMNS,),
    record_buttons=(
        RecordButton(
            "plan",
            LocalizedText("projects.plan.open", "Plan over time"),
            of="project",
            route=PLAN.route,
            permission="projects.task.read",
            param="project_id",
        ),
    ),
    code="projects",
    links=(
        LinkRef(
            "dotmac_projects.building_wish_link:module", ("projects", "qualification")
        ),
        LinkRef("dotmac_projects.customer_had_link:module", ("projects", "customers")),
        LinkRef("dotmac_projects.customer_link:module", ("projects", "customers")),
        # HR's list of the joining and leaving steps
        LinkRef(
            "dotmac_projects.staff_steps:module",
            ("people", "people_lists", "projects"),
        ),
    ),
    version="0.1.0a3",
    dependencies=("party",),
    works_with=(
        "ticketing",
        "sales",
        "work_orders",
        "staff_workspace",
        "campaigns",
        "customers",
        "fiber_plant",
        "services",
        "integration",
        "inventory",
    ),
    api_routers=(project_share.router,),
    jobs=(
        JobSpec(
            code="project_share",
            handler="dotmac_projects.project_share:job",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description="Keep the project list other applications read.",
        ),
    ),
    own_choices=(Partner("projects.project", member_projects),),
    extension_points=(
        # the page asks each giver's own right of who reads it
        ExtensionPoint(
            COSTS_POINT,
            Partner,
            asks=(
                Ask("totals", when="page", shown="own_right"),
                Ask("note", when="page", shown="own_right"),
            ),
        ),
        ExtensionPoint(
            CONTRACTOR_BAR_POINT,
            Partner,
            # a stop stands while its module is off
            absent=Absence.STILL_ASKED,
            asks=(Ask("why_not", when="save", shown="asker:projects.project"),),
        ),
        ExtensionPoint(
            CUSTOMER_PERSON_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:projects.project"),),
        ),
        ExtensionPoint(
            SALE_PERSON_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="asker:projects.project"),),
        ),
        ExtensionPoint(
            LEAVING_DAY_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("days", when="page", shown="own_right"),),
        ),
        ExtensionPoint(
            VISITS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("finished_at", when="save"),),
        ),
        ExtensionPoint(
            TASK_DOCUMENTS_POINT, TaskDocuments, asks=(Ask("held", when="save"),)
        ),
        ExtensionPoint(
            TASK_FILE_READERS_POINT,
            TaskFileReaders,
            # it keeps files from readers: asked also while its module is off
            absent=Absence.STILL_ASKED,
            asks=(Ask("about", when="save"),),
            names={"right": "right"},
        ),
    ),
    outbox_event_types=(VISIT_ASKED_EVENT, INSTALLED_EVENT),
    setting_domains=("projects",),
    settings_groups=(SettingsGroup("projects", _TITLE, order=62),),
    settings_pages=(
        SettingsPageSpec(
            code="projects.steps",
            title=_TITLE,
            group="projects",
            fields=(
                SettingsField(
                    "projects", VISIT_FINISHES_TASK.key, "switch", section="steps"
                ),
                SettingsField(
                    "projects", TELL_DEADLINES.key, "switch", section="steps"
                ),
                SettingsField("projects", DEADLINE_DAYS.key, "number", section="steps"),
                SettingsField(
                    "projects", CUSTOMERS_SEE.key, "switch", section="portal"
                ),
                SettingsField("projects", SHOW_SOLD.key, "switch", section="portal"),
                SettingsField(
                    "projects", CONTRACTORS_SEE.key, "switch", section="portal"
                ),
            ),
            sections=(
                SettingsSection("steps", _SECTION),
                SettingsSection("portal", _PORTAL_SECTION),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    words=(
        _TITLE,
        _SECTION,
        _PORTAL_SECTION,
        *audit_words({OWN_ACCEPTED: "Accepted by the one who handed it in"}),
    ),
    audit_actions=(OWN_ACCEPTED,),
    contributions=(
        Contribution("sales.line_work", Partner("projects.sold", SoldLines())),
        Contribution("inventory.own_jobs", Partner("projects", OwnTasks())),
        Contribution(COSTS_POINT, Partner("projects.hours", HoursCost())),
        Contribution("fiber_plant.build_requests", Partner("projects", BuildFor())),
        Contribution(
            WORK_POINT,
            WorkSource(
                "projects.tasks",
                model=ProjectTask,
                holder="assignee_id",
                statuses=("backlog", "todo", "in_progress", "blocked", "review"),
                due="due_at",
                first=("priority", ("high", "urgent", "critical")),
                finish="done",
            ),
        ),
        Contribution("campaigns.tasks", Partner("projects", CampaignTasks())),
        # for the daily catch-up of who listens to INSTALLED_EVENT
        Contribution(
            "services.project_installations", Partner("projects", InstalledSteps())
        ),
        Contribution(
            "services.expected_work",
            Partner("projects", OpenSteps()),
            lets_see=LetsSee(
                (
                    "projects.project.name",
                    "projects.task.title",
                ),
                "Who starts a service reads which project steps are still open.",
            ),
        ),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type="sales.order_line.sold.v1",
            name="projects.project_for_sold_line",
            handler="dotmac_projects.sold:line_sold",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order_line.cancelled.v1",
            name="projects.line_cancelled",
            handler="dotmac_projects.sold:line_cancelled",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order_line.plan_chosen.v1",
            name="projects.installed_for_chosen_plan",
            handler="dotmac_projects.finishing:plan_chosen",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.sent_back.v1",
            name="projects.step_for_sent_back_visit",
            handler="dotmac_projects.finishing:visit_sent_back",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.done.v1",
            name="projects.step_for_done_visit",
            handler="dotmac_projects.finishing:visit_done",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="sales.order.cancelled.v1",
            name="projects.order_cancelled",
            handler="dotmac_projects.sold:order_cancelled",
            after_absence="nothing",
        ),
    ),
    core=False,
    short_code="projects",
    migration_prefix="pj",
    migration_branch="projects",
    tables=TENANT_TABLES,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    permissions=(
        PermissionSpec(
            code=FIND_RIGHT,
            description="Let another application find tasks (on a key).",
            default_roles=("admin",),
        ),
        _right(
            PROJECT_CHANGE,
            "Make and change projects.",
            PROJECT_READ,
            BUDGET_READ,
            MILESTONE_READ,
            JOB_PAPER_READ,
            TYPE_READ,
        ),
        # opens no project: it adds the budget to projects somebody already reads
        PermissionSpec(
            code=BUDGET_READ,
            description="See and change the budget of a project.",
            default_roles=("admin",),
        ),
        _right(
            TASK_CHANGE,
            "Make and change tasks.",
            "projects.task.read",
            PROJECT_READ,
        ),
        _right(TIME_RECORD, "Write down one's own hours."),
        PermissionSpec(
            code=project_share.READ_SCOPE,
            description="Read the list of projects another application reads.",
            default_roles=("admin",),
        ),
        _right(TIME_APPROVE, "Approve hours, or send them back.", TIME_READ),
        _right(HOURS_COST_PERMISSION, "See what a project's hours cost."),
        _right(_SETTINGS, "See and change the settings of projects."),
        PermissionSpec(
            code=COMMENT_ERASE_PERMISSION,
            description=(
                "Erase the text of a withdrawn project or task comment. The line, "
                "author, date and withdrawing actor stay; the text cannot be "
                "recovered from this module. Checked inside the command."
            ),
            default_roles=("admin",),
        ),
    ),
)

__all__ = ["module"]
