"""Installable declaration for tenant reporting."""

from dotmac_files import FILE_USES_POINT
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.measures import MEASURES_POINT, Measure
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.report_declarations import LAYOUT_EXAMPLES_POINT, LayoutExample
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.status_vocabulary import StatusState, StatusVocabularySpec
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_reporting import figures, layouts, measure_lines
from dotmac_reporting import record_kinds as _record_kinds
from dotmac_reporting.duty_files import DUTY_FILE_CONTRIBUTIONS
from dotmac_reporting.exports import (
    AUDIT_ACTIONS,
    EXPORT_JOBS,
    EXPORT_PERMISSIONS,
    EXPORT_TASKS,
    FILE_USE,
    INLINE_ROWS,
    KEEP_DAYS,
)
from dotmac_reporting.health import HEALTH_SECTION
from dotmac_reporting.kept import KEPT_ON_POINT
from dotmac_reporting.layouts_web import router as layouts_router
from dotmac_reporting.models import TENANT_TABLES
from dotmac_reporting.ready import READY_REPORTS
from dotmac_reporting.web import router, template_dir
from dotmac_reporting.words import WORDS

_SETTINGS_READ = "reporting.settings.read"
_SETTINGS_MANAGE = "reporting.settings.manage"
_TEXT = {word.message_id: word for word in WORDS}


def _numbers(section: str, *specs) -> tuple[SettingsField, ...]:
    return tuple(
        SettingsField(str(spec.domain), spec.key, "number", section=section)
        for spec in specs
    )


# The exports' file rules live in the files area, one set per declared use.
_FILE_FIELDS = tuple(
    SettingsField("files", f"{FILE_USE.code}.{name}", widget, section="files")
    for name, widget in (
        ("extensions", "list_of_values"),
        ("max_bytes", "number"),
        ("csv_refuse_formulas", "switch"),
        ("csv_encodings", "list_of_values"),
        ("purge", "switch"),
    )
)

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "reporting.export.requested": "Export requested",
        "reporting.export.downloaded": "Export downloaded",
        "reporting.export.completed": "Export completed",
        "reporting.export.failed": "Export failed",
        "reporting.layout.saved": "File layout saved",
        "reporting.layout.published": "File layout published",
        "reporting.layout": "File layout",
        "reporting.view.saved": "View saved",
        "reporting.view.deleted": "View deleted",
        "reporting.period.closed": "Period closed",
        "reporting.period.signed": "Period signed off",
        "reporting.ready_report.changed": "Ready-made report changed",
        "reporting.report.emailed": "Report e-mailed",
        "reporting.export.emailed": "File e-mailed",
        "reporting.export": "Export",
        "reporting.report": "Report",
    }
)

module = ModuleManifest(
    code="reporting",
    version="0.1.0a1",
    core=False,
    short_code="reporting",
    migration_prefix="rp",
    migration_branch="reporting",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
    ),
    setting_domains=("reporting",),
    settings_pages=(
        SettingsPageSpec(
            code="reporting.general",
            title=_TEXT["reporting.page_settings"],
            group="reporting",
            fields=(
                *_numbers("exports", INLINE_ROWS, KEEP_DAYS),
                *_numbers("reports", figures.MAX_RECORDS, figures.MAX_GROUPS),
                *_numbers("reports", measure_lines.FEW_CASES),
                SettingsField(
                    str(figures.SIGN_NOT_MAKER.domain),
                    figures.SIGN_NOT_MAKER.key,
                    "switch",
                    section="reports",
                ),
                SettingsField(
                    str(layouts.CONFIRM_SEEN.domain),
                    layouts.CONFIRM_SEEN.key,
                    "switch",
                    section="exports",
                ),
                SettingsField(
                    str(layouts.SIGNED_ONLY.domain),
                    layouts.SIGNED_ONLY.key,
                    "text",
                    section="files",
                ),
                *_FILE_FIELDS,
            ),
            sections=(
                SettingsSection("exports", _TEXT["reporting.section_exports"]),
                SettingsSection("reports", _TEXT["reporting.section_reports"]),
                SettingsSection("files", _TEXT["reporting.section_files"]),
            ),
            search=("report", "export", "csv"),
            read=_SETTINGS_READ,
            manage=_SETTINGS_MANAGE,
        ),
    ),
    settings_groups=(
        SettingsGroup("reporting", _TEXT["reporting.group_settings"], order=80),
    ),
    jobs=(*EXPORT_JOBS, *figures.JOBS),
    settings_exempt=(
        SettingsExempt("wording", "reporting.export_state.values", "words_page"),
    ),
    status_vocabularies=(
        StatusVocabularySpec(
            "reporting.export_state",
            (
                StatusState(
                    "waiting",
                    LocalizedText("reporting.export_state.waiting", "Waiting"),
                    "info",
                ),
                StatusState(
                    "ready",
                    LocalizedText("reporting.export_state.ready", "Ready"),
                    "positive",
                ),
                StatusState(
                    "expired",
                    LocalizedText("reporting.export_state.expired", "Expired"),
                    "neutral",
                ),
                StatusState(
                    "failed",
                    LocalizedText("reporting.export_state.failed", "Failed"),
                    "negative",
                ),
            ),
        ),
    ),
    words=(*WORDS, *_AUDIT_WORDS, *measure_lines.WORDS),
    lists=(measure_lines.LIST,),
    column_catalogues=measure_lines.CATALOGUES,
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router, layouts_router, measure_lines.router),
            navigation=(
                WebNavItem(
                    code="reporting.reports",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=60,
                    required_any_permissions=(figures.READ,),
                ),
                WebNavItem(
                    code="reporting.layouts",
                    region="primary",
                    label=None,
                    route_name="layouts",
                    order=61,
                    required_any_permissions=(layouts.MANAGE,),
                ),
                *measure_lines.NAVIGATION,
            ),
            pages=(
                *measure_lines.WEB_PAGES,
                WebPage(measure_lines.ROUTE, measure_lines.LIST.title),
                WebPage("list", LocalizedText("reporting.page.list", "Reports")),
                WebPage(
                    "dashboards",
                    LocalizedText("reporting.page.dashboards", "Dashboards"),
                ),
                WebPage("report", LocalizedText("reporting.page.report", "Report")),
                WebPage(
                    "exports", LocalizedText("reporting.page.exports", "Past exports")
                ),
                WebPage(
                    "layouts", LocalizedText("reporting.page.layouts", "File layouts")
                ),
                WebPage(
                    "layout_edit",
                    LocalizedText("reporting.page.layout_edit", "File layout"),
                ),
                WebPage(
                    "layout_history",
                    LocalizedText("reporting.page.layout_history", "Layout history"),
                ),
                WebPage("files", LocalizedText("reporting.page.files", "Make a file")),
                WebPage(
                    "file_form",
                    LocalizedText("reporting.page.file_form", "New file"),
                ),
            ),
            templates=TemplatePackage(namespace="reporting", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    audit_actions=(
        *AUDIT_ACTIONS,
        *figures.AUDIT_ACTIONS,
        *layouts.AUDIT_ACTIONS,
    ),
    contract_version=2,
    dependencies=("files", "durable_timers"),
    permissions=(
        *_record_kinds.RIGHTS,
        *EXPORT_PERMISSIONS,
        *figures.PERMISSIONS,
        *layouts.PERMISSIONS,
        *measure_lines.PERMISSIONS,
        PermissionSpec(
            _SETTINGS_READ, "Read report settings", default_roles=("admin",)
        ),
        PermissionSpec(
            _SETTINGS_MANAGE, "Change report settings", default_roles=("admin",)
        ),
    ),
    tasks=EXPORT_TASKS,
    #: A compliance duty may have its file made and sent from a layout.
    works_with=("compliance_reporting",),
    health_sections=(HEALTH_SECTION,),
    links=(LinkRef("dotmac_reporting.files_link:module", ("reporting", "files")),),
    extension_points=(
        ExtensionPoint(MEASURES_POINT, Measure),
        ExtensionPoint(
            figures.REPORTS_POINT,
            figures.ReportDefinition,
            asks=(),
            shown="own_right",
        ),
        ExtensionPoint(
            figures.PERIOD_STATES_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("reopened_at", when="page", shown="asker:reporting.period_close"),
            ),
        ),
        ExtensionPoint(
            figures.LEFT_POINT,
            Partner,
            # that an owner has left, marked on their saved reports
            asks=(Ask("target", when="page", shown="asker:reporting.saved_report"),),
        ),
        ExtensionPoint(KEPT_ON_POINT, Partner),
        # data only, listed to who manages layouts
        ExtensionPoint(
            LAYOUT_EXAMPLES_POINT,
            LayoutExample,
            asks=(),
            shown="asker:reporting.file_layout",
            names={"data": "data"},
        ),
    ),
    contributions=(
        *DUTY_FILE_CONTRIBUTIONS,
        Contribution(FILE_USES_POINT, FILE_USE),
        *(Contribution(figures.REPORTS_POINT, item) for item in READY_REPORTS),
    ),
)
__all__ = ["module"]

# the words this module's history lines are written under, and their records
history_word("reporting.export", "export_request")
history_word("reporting.layout", "file_layout")
