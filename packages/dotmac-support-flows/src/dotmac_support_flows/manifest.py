"""A composition of five owners, installed only by an application (see the
README). It owns one table: what waits to be tried again."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_support_flows.account import ACCOUNT_PERSON
from dotmac_support_flows.breaches import BREACHES, HISTORY
from dotmac_support_flows.calendar import CALENDAR
from dotmac_support_flows.confirmation_page import router as answer_router
from dotmac_support_flows.health import SECTION
from dotmac_support_flows.models import TENANT_TABLES

_TITLE = T("support_flows.settings.title", "Ticket deadlines")

module = ModuleManifest(
    code="support_flows",
    version="0.1.0a1",
    core=False,
    short_code="supportflows",
    migration_prefix="sfl",
    migration_branch="support_flows",
    tables=TENANT_TABLES,
    platform_tables=(),
    contract_version=2,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    works_with=("customers", "reporting"),
    open_pages=(
        OpenPage(
            "GET",
            "/ticket-answer",
            "Answer about a ticket by its link",
            per_address=(300, 900),
        ),
        OpenPage(
            "GET",
            "/ticket-answer/page.js",
            "Answer about a ticket by its link",
            per_address=(300, 900),
        ),
        OpenPage(
            "POST",
            "/ticket-answer/open",
            "Answer about a ticket by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/ticket-answer/send",
            "Answer about a ticket by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
    ),
    api_routers=(answer_router,),
    health_sections=(SECTION,),
    datasets=(BREACHES,),
    links=(
        LinkRef(
            "dotmac_support_flows.customers_link:module",
            ("support_flows", "customers"),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            ACCOUNT_PERSON,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # picks the address a link goes to; no page shows it
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
    ),
    # the report is drawn where reporting runs
    contributions=(Contribution(REPORTS_POINT, HISTORY),),
    jobs=(
        JobSpec(
            code="due",
            handler="dotmac_support_flows.standard:run_due_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=30,
            max_interval_seconds=3600,
            hard_limit_seconds=300,
            description="Ticket deadlines that came due, and what waits for a retry.",
        ),
    ),
    dependencies=(
        "forms",
        "party",
        "operational_escalations",
        "response_obligations",
        "surveys",
        "ticketing",
        "workforce",
    ),
    setting_domains=("support_flows",),
    settings_groups=(SettingsGroup("support_flows", _TITLE, order=58),),
    settings_pages=(
        SettingsPageSpec(
            code="support_flows.deadlines",
            title=_TITLE,
            group="support_flows",
            fields=(
                SettingsField(
                    "support_flows", CALENDAR.key, "text", section="deadlines"
                ),
            ),
            sections=(
                SettingsSection(
                    "deadlines", T("support_flows.settings.counting", "Counting")
                ),
            ),
            read="ticketing.administer",
            manage="ticketing.administer",
        ),
    ),
)

__all__ = ["module"]
