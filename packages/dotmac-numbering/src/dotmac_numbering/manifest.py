"""Installable module declaration for the document-series allocation owner.

`mod_numbering` / prefix `nu` / branch label `numbering` are allocated in
`dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER` (`NUMBERING_MIGRATION_OWNER`,
kernel `0.1.0a65`), and this manifest must match that row exactly or the module
cannot register at all.

Both plane tuples are populated, and neither is speculative. A tenant allocates
its own invoice, credit-note and order series; the control plane allocates
vendor-side series that no tenant may read. ADR-0023 wants both DECLARED rather
than one inferred from the absence of a tenant column — which matters here more
than usual, because the two planes hold structurally identical tables and a
reader cannot tell them apart from the columns alone.

The module declares a staff page for its series and the three permissions that
page checks. Who may ALLOCATE a number stays the calling owner's decision: there
is no permission for it here.

The page is the staff console's: the kernel lets no module serve a page under
``/platform``.
"""

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    APP_RESTORES_V1,
    IDEMPOTENCY_LEDGER_V1,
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

from dotmac_numbering import definitions as _definitions  # noqa: F401 -- installs
from dotmac_numbering import record_kinds as _record_kinds  # noqa: F401
from dotmac_numbering.documents_partner import PARTNER as DOCUMENT_NUMBERS
from dotmac_numbering.health import HELD_SERIES
from dotmac_numbering.lists import ADVANCE, CATALOGUE, FORMAT, LIST, PUBLISH, READ
from dotmac_numbering.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_numbering.restore import LEFT_FREE
from dotmac_numbering.web import (
    AUDIT_ACTIONS,
    AUDIT_WORDS,
    staff_router,
    template_dir,
)

_TITLE = LocalizedText("numbering.page.series", "Document numbering")
_RESTORE_TITLE = LocalizedText("numbering.settings.restore", "After a restore")


module = ModuleManifest(
    code="numbering",
    works_with=("billing",),
    contributions=(Contribution("billing.document_numbers", DOCUMENT_NUMBERS),),
    version="0.1.0a8",
    contract_version=2,
    core=False,
    short_code="numbering",
    migration_prefix="nu",
    migration_branch="numbering",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    # Roles are common to both planes: the tenant plane needs FORCEd RLS
    # against the tenant app role, and the platform plane needs that same role
    # REVOKEd, so both halves of the isolation need the roles to exist.
    #
    # The tenant catalogue is a TENANT-plane prerequisite only. A control plane
    # that selects PLATFORM alone installs this module without a `tenants`
    # table, which is exactly the vendor-side case.
    #
    # The at-most-once ledger is a COMMON requirement, and it is the one
    # prerequisite here that nothing in this module's own DDL touches:
    # `allocate` delegates to `execute_once` / `execute_once_platform`, so the
    # tables are read at REQUEST time. Undeclared (0.1.0a1), an adopter that
    # has not run the kernel's own migrations passes every gate this module
    # has, migrates cleanly, and fails on its first allocation instead — the
    # `docs/inventories/numbering-erp-adoption-slice.md` finding. A runtime
    # dependency is still a dependency, and both planes call one of the pair.
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        # Every allocation asks whether the database was put back.
        APP_RESTORES_V1.name,
    ),
    # The page, also tenant-plane, writes the change history and reads the date in
    # the organisation's display settings.
    tenant_requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    permissions=[
        PermissionSpec(READ, "See number series.", default_roles=("admin",)),
        PermissionSpec(
            FORMAT,
            "Change the format of a number series.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            PUBLISH,
            "Put a new number format in force.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            ADVANCE,
            "Move the next number of a series forward.",
            default_roles=("admin",),
            sensitive=True,
        ),
    ],
    setting_domains=("numbering",),
    settings_pages=(
        SettingsPageSpec(
            code="numbering.restore",
            title=_RESTORE_TITLE,
            group="numbering",
            fields=(
                SettingsField("numbering", LEFT_FREE.key, "number", section="restore"),
            ),
            sections=(SettingsSection("restore", _RESTORE_TITLE),),
            search=("number", "restore", "backup"),
            read=READ,
            manage=ADVANCE,
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "numbering",
            LocalizedText("numbering.settings.group", "Document numbering"),
            order=92,
        ),
    ),
    health_sections=(HELD_SERIES,),
    lists=(LIST,),
    column_catalogues=(CATALOGUE,),
    audit_actions=list(AUDIT_ACTIONS),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(staff_router,),
            navigation=(
                WebNavItem(
                    code="numbering.series",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=92,
                ),
            ),
            pages=(
                WebPage("list", _TITLE),
                WebPage("detail", LocalizedText("numbering.page.one", "Number series")),
            ),
            templates=TemplatePackage(namespace="numbering", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
    words=(
        _TITLE,
        LocalizedText("numbering.page.one", "Number series"),
        *AUDIT_WORDS,
    ),
)


__all__ = ["module"]
