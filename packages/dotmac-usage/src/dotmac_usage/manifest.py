"""Manifest for normalized usage facts."""

from dotmac_customers import EVER_HAD_POINT, Named
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_usage import use_report
from dotmac_usage.definitions import CORRECT
from dotmac_usage.health import SECTION as _READING
from dotmac_usage.jobs import SESSION_FEED_POINT
from dotmac_usage.models import (
    TENANT_TABLES,
    UsageAcceptedMonth,
    UsageDay,
    UsageMeter,
)
from dotmac_usage.pages import RESOURCES
from dotmac_usage.report_pages import CHART, SURFACE

_SETTINGS = "usage.settings.manage"
_TITLE = LocalizedText("usage.settings.title", "Usage")
_SECTION = LocalizedText("usage.settings.counting", "Counting")

module = module_manifest(
    *RESOURCES,
    code="usage",
    version="0.1.0a3",
    core=False,
    dependencies=("customers",),
    works_with=("reporting",),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "usage.use",
                Named(
                    "Recorded use",
                    UsageDay.customer_id,
                    UsageMeter.customer_id,
                    UsageAcceptedMonth.customer_id,
                ),
            ),
        ),
        *(Contribution(REPORTS_POINT, report) for report in use_report.REPORTS),
    ),
    extension_points=(
        ExtensionPoint(
            use_report.COUNTED_POINT,
            Partner,
            asks=(Ask("target", when="page", shown="asker:usage.by_service"),),
        ),
        ExtensionPoint(
            SESSION_FEED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("reports", when="job", shown="asker:usage.by_service"),
                Ask("kept", when="job", shown="asker:usage.by_service"),
                Ask("ended_without_stop", when="job", writes=True, shown="nothing"),
            ),
        ),
    ),
    datasets=use_report.DATASETS,
    short_code="usage",
    migration_prefix="us",
    migration_branch="usage",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    setting_domains=("usage",),
    words=(_TITLE, _SECTION),
    health_sections=(_READING,),
    settings_groups=(SettingsGroup("usage", _TITLE, order=63),),
    settings_pages=(
        SettingsPageSpec(
            code="usage.general",
            title=_TITLE,
            group="usage",
            fields=(
                SettingsField(
                    "usage", "counter.stale_hours", "number", section="counting"
                ),
                SettingsField(
                    "usage", "feed.lookback_days", "number", section="counting"
                ),
            ),
            sections=(SettingsSection("counting", _SECTION),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    web_surfaces=(SURFACE,),
    column_catalogues=(CHART.catalogue,),
    permissions=(
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of usage counting.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=CORRECT,
            description="Correct a day's use.",
            default_roles=("admin",),
        ),
    ),
    jobs=(
        JobSpec(
            code="count_usage",
            handler="dotmac_usage.jobs:count_usage",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            mode="own_session",
            permissions=(CORRECT,),
            description="Count session reports and mark quiet counters.",
        ),
    ),
)

__all__ = ["module"]
