"""Installable manifest for network-domain observations."""

from dataclasses import replace
from typing import Any

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import LinkRef, ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
    Total,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText, WebNavItem, WebPage
from dotmac_kernel.wording import audit_words

from dotmac_network_observability.behind import PATHS
from dotmac_network_observability.collector import READER, SERIES
from dotmac_network_observability.connection_facts import facts as device_facts
from dotmac_network_observability.definitions import (
    OUTAGE_FROM,
    RELATIONS,
    RESOURCES,
    TELLING,
)
from dotmac_network_observability.models import TENANT_TABLES
from dotmac_network_observability.proposals import Proposals
from dotmac_network_observability.reading_removal import (
    HEALTH_SECTION,
    TIMES_COLUMNS,
    TIMES_LIST,
)
from dotmac_network_observability.reading_removal import REMOVED as READINGS_REMOVED
from dotmac_network_observability.reading_removal import router as times_router
from dotmac_network_observability.settings import (
    DOMAIN,
    SPECS,
    TROUBLES_ROLE,
)
from dotmac_network_observability.troubles import TROUBLES, held
from dotmac_network_observability.watch_link import Watch

_TITLE = LocalizedText("network_observability.settings.title", "Monitoring")
_GROUP = LocalizedText("network_observability.settings.group", "Monitoring")
_SECTION = LocalizedText("network_observability.settings.readings", "Readings")
_NOBODY = LocalizedText(
    "network_observability.settings.nobody_told",
    "No role is told of troubles other modules report: the super administrators are.",
)


def _nobody_told(db: Any, tenant_id: Any) -> tuple[LocalizedText, dict] | None:
    said = resolve_value(db, DOMAIN, TROUBLES_ROLE.key, tenant_id=tenant_id)
    return None if str(said or "").strip() else (_NOBODY, {})


def _told_lines(context: HealthContext) -> list[HealthLine]:
    """Whether the role told of troubles is anybody."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        return []
    role = str(
        resolve_value(context.db, DOMAIN, TROUBLES_ROLE.key, tenant_id=tenant_id) or ""
    ).strip()
    if role and held(context.db, tenant_id, role):
        return [HealthLine("Role told of troubles", role, WORKING)]
    empty = f"The role {role} is empty" if role else "No role is set"
    return [
        HealthLine(
            "Role told of troubles",
            f"{empty}: network troubles go to the super administrators",
            NOT_WORKING,
        )
    ]


_HEALTH = HealthSection(
    "network_observability.told",
    LocalizedText("network_observability.health.told", "Who hears of network alarms"),
    _told_lines,
    order=75,
    alarm="workday",
)

_WIDGETS = {"integer": "number", "boolean": "switch"}

_HOURS = "network_observability.measurement_hour"
#: Performance over the period a person chooses, from the hourly readings kept
#: (how long is a setting). Lowest and highest; a report has no average.
_REPORTS = (
    ReportDefinition(
        "network_observability.readings_by_device",
        "Readings by device",
        ReportShape(
            _HOURS,
            group_by=("subject_ref", "metric_code"),
            totals=(
                Total("lowest", "min"),
                Total("highest", "max"),
                Total("readings"),
            ),
            by_date="hour",
        ),
    ),
)

module = module_manifest(
    *RESOURCES,
    extension_points=(
        ExtensionPoint(
            READER,
            Partner,
            asks=(
                Ask("read", when="job", shown="asker:network_observability.reading"),
            ),
        ),
        ExtensionPoint(
            PATHS,
            Partner,
            asks=(Ask("above", when="job", shown="asker:network_observability.alert"),),
        ),
        ExtensionPoint(
            TROUBLES,
            Partner,
            # names of devices, ports, servers and connections, kept as alerts
            asks=(
                Ask("rising", when="job", shown="asker:network_observability.alert"),
            ),
        ),
        ExtensionPoint(
            SERIES,
            Partner,
            asks=(
                Ask("since", when="job", shown="asker:network_observability.reading"),
                Ask("states", when="job", shown="asker:network_observability.reading"),
            ),
        ),
        ExtensionPoint(
            TELLING,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("roles", when="save"),
                Ask("groups", when="save"),
                Ask("take", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            OUTAGE_FROM,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("may", when="save", shown="nothing"),
                Ask("name", when="page"),
                Ask("shows", when="page"),
                Ask("declare", when="save", writes=True),
            ),
        ),
    ),
    links=(
        LinkRef(
            "dotmac_network_observability.telling:module",
            ("network_observability", "template_studio", "operational_escalations"),
        ),
    ),
    relations=RELATIONS,
    contributions=(
        Contribution(
            "services.connection_facts",
            Partner("network_observability", device_facts),
            lets_see=LetsSee(
                (
                    "network_observability.watched_device.reachable",
                    "network_observability.watched_device.read_at",
                ),
                "Who checks a service's connection reads whether its device answered.",
            ),
        ),
        Contribution(
            "network_inventory.device_watch", Partner("network_observability", Watch())
        ),
        Contribution(
            "network_assurance.alarms",
            Partner("network_observability", Proposals()),
        ),
        *(Contribution(REPORTS_POINT, report) for report in _REPORTS),
    ),
    works_with=(
        "services",
        "network_assurance",
        "network_inventory",
        "template_studio",
        "operational_escalations",
        "reporting",
    ),
    health_sections=(_HEALTH, HEALTH_SECTION),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("network_monitoring", _GROUP, order=71),),
    settings_pages=(
        SettingsPageSpec(
            code="network_observability.monitoring",
            title=_TITLE,
            group="network_monitoring",
            fields=tuple(
                SettingsField(
                    str(DOMAIN),
                    spec.key,
                    _WIDGETS.get(spec.value_type.value, "text"),
                    section="readings",
                )
                for spec in SPECS
            ),
            sections=(SettingsSection("readings", _SECTION),),
            read="network_observability.watched_device.read",
            manage="network_observability.watched_device.change",
            standing=_nobody_told,
        ),
    ),
    words=(
        _TITLE,
        _GROUP,
        _SECTION,
        _NOBODY,
        *audit_words({READINGS_REMOVED: "Old readings removed"}),
    ),
    audit_actions=(READINGS_REMOVED,),
    lists=(TIMES_LIST,),
    column_catalogues=(TIMES_COLUMNS,),
    jobs=(
        JobSpec(
            code="collect_readings",
            handler="dotmac_network_observability.collector:collect",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            hard_limit_seconds=300,
            description="Read the watched devices whose turn it is.",
        ),
        JobSpec(
            code="roll_up_readings",
            handler="dotmac_network_observability.collector:roll_up_readings",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=3600,
            hard_limit_seconds=300,
            description="Keep old readings as one line an hour.",
        ),
    ),
    code="network_observability",
    version="0.1.0a1",
    core=False,
    short_code="netobs",
    migration_prefix="no",
    migration_branch="network_observability",
    tables=TENANT_TABLES,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
)
# the keeping times page beside the pages the records bring
module = replace(
    module,
    web_surfaces=tuple(
        replace(
            surface,
            routers=(*surface.routers, times_router),
            pages=(
                *surface.pages,
                WebPage(TIMES_LIST.route, TIMES_LIST.title),
            ),
            navigation=(
                *surface.navigation,
                WebNavItem(
                    code=TIMES_LIST.code,
                    region="primary",
                    label=None,
                    route_name=TIMES_LIST.route,
                    order=190,
                ),
            ),
        )
        if surface.code == "staff"
        else surface
        for surface in module.web_surfaces
    ),
)

__all__ = ["module"]
