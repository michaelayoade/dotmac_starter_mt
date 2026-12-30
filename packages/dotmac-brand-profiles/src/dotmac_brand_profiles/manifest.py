"""Brand Profiles' `ModuleManifest` — the seventeenth stateful module.

Must match `BRAND_PROFILES_MIGRATION_OWNER` in the kernel ledger exactly:
`short_code="brand"` -> `mod_brand`, `migration_prefix="bp"` -> `bp_0001_...`,
`migration_branch="brand_profiles"`.

## Genuinely dual-plane, and this is the ADR-0023 case rather than an aspiration

Both plane tuples are populated, and a named assembly exists on each side TODAY:

- TENANT — Sub, whose 897-LOC production `BrandProfile` this is extracted from.
  An operator brands its own portals and a reseller or organization overrides
  within that tenant.
- PLATFORM — the vendor control plane, branding a deployment it ships. This is
  the OEM case, and the only one that needs HOST bindings: a profile has to be
  selectable before any tenant is resolved.

`supported_plane_sets` lists all three combinations because both products are
real and neither installs the other's plane. Sub selects TENANT; Vendor selects
PLATFORM; a future workspace could select both. ADR-0028: the assembly makes an
explicit `ModulePlaneSelection`, and a missing or unsupported one fails the
static composition rather than defaulting.

## Audit

The platform plane declares one action. The tenant plane's are written by the
versions pages, which know who acted; the version row records the rest.

## Prerequisites differ per plane, which is the point of declaring them per plane

- COMMON: the at-most-once ledger, written at REQUEST time by every upsert
  (hard rule 23, ADR-0014), and the database roles, because the tenant plane
  needs FORCEd RLS against the tenant app role and the platform plane needs that
  same role REVOKEd — both halves need the roles to exist.
- TENANT only: the tenant catalogue and `app_current_tenant_id()`, which every
  RLS policy calls. A control plane selecting PLATFORM alone installs this module
  without a `tenants` table at all, which is exactly the vendor-side case and the
  reason this is not a COMMON requirement.
- The tenant audit log is a tenant-plane effect and the platform audit log a
  platform-plane one, declared on their own planes for the same reason.
"""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PLATFORM_AUDIT_LOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.public_routes import PublicRouter
from dotmac_kernel.settings_pages import SettingsExempt, SettingsGroup, SettingsPageSpec
from dotmac_kernel.status_vocabulary import StatusState, StatusVocabularySpec
from dotmac_kernel.web_surfaces import (
    BrowserCapabilityRequirement,
    LocalizedText,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_brand_profiles.assets import THEME_PATH, build_public_router
from dotmac_brand_profiles.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_brand_profiles.seller import PARTNER as SELLER
from dotmac_brand_profiles.versions import MANAGE, PUBLISH, READ
from dotmac_brand_profiles.web import router as web_router
from dotmac_brand_profiles.words import WORDS, default_words, word_id

#: The settings groups these pages sit in. The APP lists its groups (and a tenant
#: renames and orders them); a page naming a group the app lacks stops the start.
GROUP_ORGANISATION = "organisation"
GROUP_BRANDING = "branding"


def _overview(page: str):
    from dotmac_kernel.settings_pages import SettingsOverviewRow

    def rows(db, tenant_id, words):
        from dotmac_brand_profiles import pages

        return [
            SettingsOverviewRow(label, value, source)
            for label, value, source in pages.overview_rows(db, tenant_id, words, page)
        ]

    return rows


#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "platform_brand_profile.changed": "Brand changed",
        "platform_brand_profile": "Brand",
        "brand_profiles.version.create": "Brand draft made",
        "brand_profiles.version.update": "Brand draft changed",
        "brand_profiles.version.publish": "Brand published",
        "brand_profiles.version.restore": "Brand restored",
        "brand_profiles.version.publish_refused": "Brand publishing refused",
        "brand_profiles.version.discard": "Brand draft discarded",
        "brand_profile": "Brand",
    }
)

module = ModuleManifest(
    code="brand_profiles",
    works_with=("billing",),
    contributions=(Contribution("billing.seller", SELLER),),
    stays_on="the application's name and look come from it",
    extension_points=(
        # a yes or no; the refusal is in fixed words
        ExtensionPoint(
            "brand_profiles.details_in_use",
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("in_use", when="save", shown="nothing"),),
        ),
    ),
    settings_exempt=(
        SettingsExempt("wording", "brand_profiles.version_status.values", "words_page"),
        SettingsExempt("wording", "brand_profiles.words", "words_page"),
    ),
    version="0.1.0a1+dev",
    core=False,
    short_code="brand",
    migration_prefix="bp",
    migration_branch="brand_profiles",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    requires=(MODULE_DATABASE_ROLES_V1.name, IDEMPOTENCY_LEDGER_V1.name),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name, TENANT_AUDIT_LOG_V1.name),
    platform_requires=(PLATFORM_AUDIT_LOG_V1.name,),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    audit_actions=(
        "platform_brand_profile.changed",
        "brand_profiles.version.create",
        "brand_profiles.version.update",
        "brand_profiles.version.publish",
        "brand_profiles.version.restore",
        "brand_profiles.version.publish_refused",
        "brand_profiles.version.discard",
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router,),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
            # Every GET page named once; settings pages and navigation refer to
            # these route names.
            pages=tuple(
                WebPage(
                    route,
                    LocalizedText(
                        word_id(f"{route}_title"), default_words()[f"{route}_title"]
                    ),
                )
                for route in ("organisation", "branding")
            ),
            # No menu entries of its own: the pages sit in the Settings area's
            # groups, inside its frame (one place, one left menu).
        ),
    ),
    permissions=(
        PermissionSpec(
            code=READ,
            description="View the organisation and branding pages and brand history.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=PUBLISH,
            description="Put a brand draft or an earlier brand version in force.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=MANAGE,
            description=(
                "Draft changes of the organisation and branding and upload logos. "
                "Every change records who and why."
            ),
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="brand.organisation",
            title="Organisation",
            group=GROUP_ORGANISATION,
            order=10,
            route="organisation",
            search=("legal name", "address", "support", "sender"),
            read=READ,
            manage=MANAGE,
            overview=_overview("organisation"),
        ),
        SettingsPageSpec(
            code="brand.branding",
            title="Branding",
            group=GROUP_BRANDING,
            order=10,
            route="branding",
            search=("logo", "colour", "name", "icon", "history"),
            read=READ,
            manage=MANAGE,
            overview=_overview("branding"),
        ),
    ),
    # The groups these pages sit in, declared here so the app needs no entry of
    # its own (it may still relabel, reorder or merge them).
    settings_groups=(
        SettingsGroup(
            code=GROUP_ORGANISATION,
            title=LocalizedText(word_id("group_organisation"), "Organisation"),
            order=10,
        ),
        SettingsGroup(
            code=GROUP_BRANDING,
            title=LocalizedText(word_id("group_branding"), "Branding"),
            order=20,
        ),
    ),
    # The four public addresses (stylesheet, logo, dark logo, icon). Read from
    # the app at request time; the assembly opts in to each path
    # (`ProductAssemblySpec.public_route_paths`, see `assets.PUBLIC_PATHS`). The
    # stylesheet alone may answer on the platform host with no tenant.
    public_routes=(
        PublicRouter(
            router=build_public_router(),
            platform_host_paths=frozenset({THEME_PATH}),
        ),
    ),
    status_vocabularies=(
        StatusVocabularySpec(
            "brand_profiles.version_status",
            (
                StatusState(
                    "draft",
                    LocalizedText("brand_profiles.version_status.draft", "Draft"),
                    "neutral",
                ),
                StatusState(
                    "active",
                    LocalizedText("brand_profiles.version_status.active", "Active"),
                    "positive",
                ),
                StatusState(
                    "retired",
                    LocalizedText("brand_profiles.version_status.retired", "Retired"),
                    "info",
                ),
            ),
        ),
    ),
    words=(*WORDS, *_AUDIT_WORDS),
)

__all__ = ["module"]
