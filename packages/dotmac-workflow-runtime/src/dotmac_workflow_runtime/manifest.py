"""Installable declaration: automation rules, and the workflow runtime."""

from dotmac_kernel.automation_port import READY_SETS_POINT, ReadySet
from dotmac_kernel.contributions import (
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_workflow_runtime import automation_events
from dotmac_workflow_runtime import details as _details  # noqa: F401
from dotmac_workflow_runtime import record_kinds as _record_kinds  # noqa: F401
from dotmac_workflow_runtime.automation_models import AUTOMATION_TABLES
from dotmac_workflow_runtime.automation_web import router, template_dir
from dotmac_workflow_runtime.automations import DOMAIN, MANAGE, READ, STOP
from dotmac_workflow_runtime.health import SECTION
from dotmac_workflow_runtime.models import TENANT_TABLES
from dotmac_workflow_runtime.ready_steps import check_links
from dotmac_workflow_runtime.record_line import CATALOGUE as LINE_CATALOGUE
from dotmac_workflow_runtime.record_line import LIST as LINE_LIST
from dotmac_workflow_runtime.record_line import READ as LINE_READ
from dotmac_workflow_runtime.record_line import RELATIONS as LINE_RELATIONS
from dotmac_workflow_runtime.record_line import ROUTE as LINE_ROUTE
from dotmac_workflow_runtime.work import FAILED_RUNS

_SETTINGS_TITLE = LocalizedText("workflow.settings.title", "Automations")
_SETTINGS = SettingsPageSpec(
    code="workflow.automations",
    title=_SETTINGS_TITLE,
    group="automations",
    fields=(
        SettingsField(DOMAIN.value, "chain_depth", "number", section="limits"),
        SettingsField(DOMAIN.value, "records_per_run", "number", section="limits"),
        SettingsField(DOMAIN.value, "tries", "number", section="limits"),
        SettingsField(DOMAIN.value, "retry_minutes", "number", section="limits"),
        SettingsField(DOMAIN.value, "wait_days", "number", section="limits"),
    ),
    sections=(
        SettingsSection("limits", LocalizedText("workflow.settings.limits", "Limits")),
    ),
    read=MANAGE,
    manage=MANAGE,
)

#: One switch for all rules, with its own right.
_STOP_SETTINGS = SettingsPageSpec(
    code="workflow.automations_stop",
    title=LocalizedText("workflow.settings.stop", "Stop all rules"),
    group="automations",
    fields=(SettingsField(DOMAIN.value, "rules_stopped", "switch", section="all"),),
    sections=(
        SettingsSection("all", LocalizedText("workflow.settings.all", "All rules")),
    ),
    read=STOP,
    manage=STOP,
)

module = ModuleManifest(
    extension_points=(
        # no words yet: the asker saves on whatever goes wrong, so "refuse"
        # would be untrue
        ExtensionPoint(automation_events.RECORD_HAPPENED, Partner),
        ExtensionPoint(
            READY_SETS_POINT,
            ReadySet,
            on_install=check_links,
            asks=(),
            shown="asker:workflow_runtime.automation_rule",
        ),
    ),
    code="workflow_runtime",
    # a lead's page shows the line: sales' record, with sales only
    works_with=("staff_workspace", "sales"),
    contributions=(Contribution(WORK_POINT, FAILED_RUNS),),
    version="0.1.0a1",
    core=False,
    short_code="workflow",
    migration_prefix="wr",
    migration_branch="workflow_runtime",
    tables=(*TENANT_TABLES, *AUTOMATION_TABLES),
    platform_tables=(),
    setting_domains=(DOMAIN.value,),
    settings_pages=(_SETTINGS, _STOP_SETTINGS),
    settings_groups=(SettingsGroup("automations", _SETTINGS_TITLE, order=58),),
    permissions=(
        PermissionSpec(READ, "See automations and their runs.", ("admin",)),
        PermissionSpec(
            MANAGE,
            "Make and change automations. A rule does no more than its maker may.",
            ("admin",),
            # the list, the sets and the runs their presses stand on (D-1779)
            opens=(READ,),
        ),
        PermissionSpec(STOP, "Stop all rules, and start them again.", ("admin",)),
        PermissionSpec(
            LINE_READ,
            "See on a record what the automations did and will do with it.",
            ("admin",),
        ),
    ),
    health_sections=(SECTION,),
    lists=(LINE_LIST,),
    column_catalogues=(LINE_CATALOGUE,),
    relations=LINE_RELATIONS,
    jobs=(
        JobSpec(
            code="automation_run_due",
            handler="dotmac_workflow_runtime.automation_job:run_due_job",
            plane=ModulePlane.TENANT,
            interval_seconds=60,
            description="Do what the automation rules have waiting.",
            # one transaction a run, each with its maker's rights and no other
            mode="own_session",
            acts_for="stored_person",
            stored_person=(
                "dotmac_workflow_runtime.automation_models:AutomationRule.maker_id"
            ),
        ),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            navigation=(
                WebNavItem(
                    code="workflow.automations",
                    region="primary",
                    label=None,
                    route_name="list",
                    required_any_permissions=(READ,),
                ),
            ),
            pages=(
                WebPage(
                    "list",
                    LocalizedText("workflow.page.automations", "Automations"),
                ),
                WebPage("new", LocalizedText("workflow.page.new", "New rule")),
                WebPage("edit", LocalizedText("workflow.page.edit", "Rule")),
                WebPage("runs", LocalizedText("workflow.page.runs", "Rule runs")),
                WebPage("sets", LocalizedText("workflow.page.sets", "Ready-made sets")),
                WebPage(LINE_ROUTE, LINE_LIST.title),
            ),
            templates=TemplatePackage(namespace="workflow", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    outbox_event_types=(automation_events.MISSED,),
    event_handlers=(
        EventHandlerSpec(
            event_type=automation_events.MISSED,
            name="workflow_runtime.tell_again",
            handler="dotmac_workflow_runtime.automation_events:tell_again",
            after_absence="nothing: what happened while this was off is not told",
        ),
    ),
)

__all__ = ["module"]
