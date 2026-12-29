"""Installable module declaration for the import-run ledger."""

from dotmac_files import FILE_USES_POINT
from dotmac_kernel.contributions import Ask, Contribution, ExtensionPoint
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import (
    BrowserCapabilityRequirement,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_imports import record_kinds as _record_kinds  # noqa: F401
from dotmac_imports.access import SEE_ALL_PERMISSION
from dotmac_imports.files import RELEASE_JOBS, SOURCE_USE
from dotmac_imports.host import HOST_POINT, ImportHost, require_host
from dotmac_imports.kinds import (
    KINDS_POINT,
    LAYOUTS_POINT,
    ImportKind,
    LayoutExample,
)
from dotmac_imports.layouts import LAYOUT
from dotmac_imports.models import TENANT_TABLES
from dotmac_imports.pages import AUDIT_ACTIONS
from dotmac_imports.settings import (
    ATOMIC_MAX_ROWS,
    DATE_ORDER,
    DECIMAL_SIGN,
    GOOD_ROWS_MAX_ROWS,
    KEEP_FILE_DAYS,
    NO_PROGRESS_MINUTES,
    UNDO_DAYS,
    UNMATCHED_DAYS,
)
from dotmac_imports.tasks import TASKS
from dotmac_imports.web import staff_router, template_dir
from dotmac_imports.words import (
    FILES_TITLE,
    GROUP_TITLE,
    LIMITS_TITLE,
    PAGE_TITLE,
    WORDS,
)

_SETTINGS_READ = "imports.settings.read"
_SETTINGS_MANAGE = "imports.settings.manage"

module = module_manifest(
    LAYOUT,
    code="imports",
    version="0.2.0a2",
    core=False,
    contract_version=2,
    dependencies=("files",),
    short_code="imports",
    links=(
        LinkRef(
            "dotmac_imports.standard_host:module",
            ("imports", "files", "durable_timers"),
        ),
    ),
    migration_prefix="im",
    migration_branch="imports",
    tables=TENANT_TABLES,
    # Needs a tenant catalogue for its foreign keys, roles to grant to, the
    # tenant settings store and the audit trail its pages write. The assembly
    # binds these effects to the revisions that supply them.
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
    ),
    setting_domains=("imports",),
    settings_pages=(
        SettingsPageSpec(
            code="imports.general",
            title=PAGE_TITLE,
            group="imports",
            fields=(
                *(
                    SettingsField(
                        str(spec.domain), spec.key, "number", section="limits"
                    )
                    for spec in (
                        ATOMIC_MAX_ROWS,
                        GOOD_ROWS_MAX_ROWS,
                        NO_PROGRESS_MINUTES,
                        KEEP_FILE_DAYS,
                        UNMATCHED_DAYS,
                        UNDO_DAYS,
                    )
                ),
                *(
                    SettingsField(
                        str(spec.domain), spec.key, "choice", section="limits"
                    )
                    for spec in (DATE_ORDER, DECIMAL_SIGN)
                ),
                # The rules of an uploaded file live in the files area.
                *(
                    SettingsField(
                        "files", f"{SOURCE_USE.code}.{name}", widget, section="files"
                    )
                    for name, widget in (
                        ("extensions", "list_of_values"),
                        ("max_bytes", "number"),
                        ("csv_refuse_formulas", "switch"),
                        ("csv_encodings", "list_of_values"),
                        ("purge", "switch"),
                    )
                ),
            ),
            sections=(
                SettingsSection("limits", LIMITS_TITLE),
                SettingsSection("files", FILES_TITLE),
            ),
            search=("import", "csv"),
            read=_SETTINGS_READ,
            manage=_SETTINGS_MANAGE,
        ),
    ),
    settings_groups=(SettingsGroup("imports", GROUP_TITLE, order=85),),
    words=WORDS,
    permissions=(
        PermissionSpec(
            SEE_ALL_PERMISSION,
            "Open imports other people started",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            _SETTINGS_READ, "Read import settings", default_roles=("admin",)
        ),
        PermissionSpec(
            _SETTINGS_MANAGE, "Change import settings", default_roles=("admin",)
        ),
    ),
    # What each owning module contributes: one entry per kind of data.
    extension_points=(
        ExtensionPoint(
            KINDS_POINT,
            ImportKind,
            key="code",
            asks=(
                # check, exists, check_file and write: their answers are kept on
                # the run; every reader of it needs the kind's rights
                # (`access.require_run`), also who may see all runs
                Ask("check", when="save", shown="entry_right"),
                Ask("exists", when="save", shown="entry_right"),
                Ask("identity", when="save", shown="own_right"),
                Ask("check_file", when="save", shown="entry_right"),
                Ask("has_own_number", when="save", shown="own_right"),
                Ask("locks", when="save", shown="own_right"),
                Ask("show_reason", when="save", shown="own_right"),
                Ask("undo", when="save", shown="own_right"),
                Ask("acquire", when="save", shown="own_right", writes="locks"),
                Ask("write", when="save", writes=True, shown="entry_right"),
            ),
            names={"permission": "right"},
        ),
        # What the application says about itself; without it, no start.
        ExtensionPoint(
            HOST_POINT,
            ImportHost,
            key="code",
            on_install=require_host,
            asks=(Ask("start", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            LAYOUTS_POINT,
            LayoutExample,
            key="code",
            asks=(),
            shown="own_right",
            names={"kind": "entry:imports.kinds"},
        ),
    ),
    contributions=(Contribution(FILE_USES_POINT, SOURCE_USE),),
    jobs=RELEASE_JOBS,
    tasks=TASKS,
    audit_actions=AUDIT_ACTIONS,
    web_surfaces=(
        WebSurfaceContribution(
            code="runs",
            facet="staff_admin",
            routers=(staff_router,),
            navigation=(
                WebNavItem(
                    code="imports.runs",
                    region="primary",
                    label=None,
                    route_name="list",
                ),
            ),
            pages=(
                WebPage("list", LocalizedText("imports.page.list", "Imports")),
                WebPage("new", LocalizedText("imports.page.new", "New import")),
                WebPage("match", LocalizedText("imports.page.match", "Match columns")),
                WebPage("run", LocalizedText("imports.page.run", "Import")),
            ),
            fragments=("status", "template", "rejected"),
            templates=TemplatePackage(namespace="imports", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
)

__all__ = ["module"]
