"""The reference assembly's ProductAssemblySpec (kernel-boundary Task 3A).

This is the one place the reference application declares what it IS: its feature
modules (`FEATURE_MODULES`, assembly-owned), the presentation packages it
composes, plus the deployment-driven surface switches read from the environment.
`app/main.py` builds `app` from this spec via `dotmac_kernel.create_app`.

**`dotmac-ui` adoption (ADR-0006 U1, and the D5 consumer boundary).** The
assembly — not the kernel — composes the shared design system. The assembly
independently imports modules, `dotmac-ui` and the kernel; modules may import the
kernel, while `dotmac-ui` imports none of them. Three declarations
compose it:

- `packaged_static_dirs` layers `dotmac_ui`'s packaged assets into the existing
  `/static` mount (under any assembly-owned file, over the kernel's), so
  `/static/dotmac-ui/dotmac-ui-1.css` resolves from the installed package
  rather than from a vendored copy;
- the first `stylesheets` entry puts the package `<link>` in every page's
  `<head>`, at the URL
  `dotmac_ui.stylesheet_url()` builds, complete with its own content-derived
  cache-busting token;
- the second entry loads `/branding/theme.css`, served by
  `dotmac-brand-profiles` from the tenant's brand profile; that module is the
  only owner of brand data and its public addresses.

Note what is NOT here: no Tailwind step, no build, no toolchain agreement
(ADR-0006 D3). This assembly compiles its own CSS with Tailwind v4; the design
system arrives already compiled, and a product on Tailwind v3 — or on no
Tailwind at all — consumes the same package and adapter contract.

The spec deliberately leaves `assembly_template_dir` / `assembly_static_dir`
unset — the reference app renders the kernel's packaged templates and serves the
kernel's static assets directly, with no override. A downstream product sets
those to layer its own look over the kernel's.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path

import dotmac_brand_profiles
import dotmac_customers.manifest
import dotmac_durable_timers.manifest
import dotmac_files
import dotmac_numbering.manifest
import dotmac_party.manifest
import dotmac_records
import dotmac_settings_admin
import dotmac_settings_admin.history
import dotmac_staff_workspace
import dotmac_template_studio
import dotmac_ticketing.screens.manifest
import dotmac_ui
from dotmac_brand_profiles.assets import PUBLIC_PATHS as BRAND_PUBLIC_PATHS
from dotmac_customers.legal import PUBLIC_PATHS as LEGAL_PUBLIC_PATHS
from dotmac_durable_timers.health import HEALTH_SINK_PROVIDER_KEY, LoggingHealthSink
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import (
    ProductAssemblySpec,
    RequestEvidenceConfigurationV1,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.brand_identity import THEME_PATH
from dotmac_kernel.config import settings
from dotmac_kernel.features import load_manifests
from dotmac_kernel.permission_provisioning import (
    RoleDefinition,
    RoleGrantProfile,
    start_grants,
)
from dotmac_kernel.calendar_web import calendar_module
from dotmac_kernel.places_web import places_modules
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.platform_auth import (
    PLATFORM_COOKIE,
    PLATFORM_COOKIE_AUTHENTICATION,
)
from dotmac_kernel.request_evidence import TrustedProxyPolicy
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
)
from dotmac_settings_admin.audit_seam import configure_audit_writer
from dotmac_settings_admin.seed import clear_stored_defaults
from dotmac_staff_workspace.list_routes import list_page_handler
from dotmac_staff_workspace.record_routes import record_page_handler

from app import brand_pictures, reference_settings
from app.features import FEATURE_MODULES
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS


def _staff_landing_route(disabled_modules: frozenset[str]) -> WebRouteRef | None:
    """The staff facet's landing route, or None when its owner is disabled.

    A
    facet may only reference a route this exact assembly actually mounts. The
    `web` feature is `core=False`, so `DISABLED_FEATURES=web` removes it from
    the enabled set `create_app` builds the surface registry from — and an
    unconditional `landing_route` pointing at its dashboard would then fail
    route resolution and take the whole boot down, instead of dropping the one
    route the switch is documented to drop
    (`tests/unit/test_web_surface.py::test_disabled_features_web_still_leaves_other_admin_routes_mounted`).
    """
    if "web" in disabled_modules:
        return None
    return WebRouteRef("web", "legacy", "dashboard")


def _product_brand() -> dotmac_brand_profiles.BrandDefaults:
    """The product's own brand, the level below every tenant's profile. A
    deployment replaces these values; a tenant overrides them on its own page."""
    return dotmac_brand_profiles.BrandDefaults(
        display_name="Starter",
        tagline="A DotMac starter application",
        primary_color="#206a07",
        accent_color="#06b6d4",
    )


# Template Studio owns the CHECKING of a template's placeholders; the product
# owns the VOCABULARY (ADR-0006 § 5b, ADR-0008 — a vocabulary is a declaration
# registry, never an enum). Registered at import time, exactly like a
# `SettingSpec`, and BEFORE the spec below so the module's admin screens can
# offer it.
#
# This is the reference assembly, so the set is deliberately minimal and
# product-neutral: the values any deployment can supply about the tenant and the
# recipient it is writing to. A real product replaces this with one context per
# send path it actually implements — a context must never declare a variable its
# sender cannot produce, because the whole guarantee is that a saved template is
# renderable.
dotmac_template_studio.register_contexts(
    dotmac_template_studio.RenderContext(
        name="default",
        variables=(
            "recipient_name",
            "recipient_email",
            "tenant_name",
            "portal_url",
        ),
        description="Values any send path in the reference assembly can supply.",
    )
)

# Stateless settings-admin owns no audit storage and cannot declare the audit
# prerequisite, so the assembly (which runs the kernel lineage) binds the writer.
configure_audit_writer(write_audit_event)

logger = logging.getLogger(__name__)

# Where uploaded files are kept. The web process and the job runner must see the
# same directory: the runner deletes the bytes of files marked for deletion.
# A restored copy of that storage only while files are being put back from it.
dotmac_files.install_local_storage(
    settings.files_storage_dir, restored_copy=settings.files_restored_copy_dir
)

_DISABLED_MODULES = frozenset(settings.disabled_feature_set)


async def _seed_setting_defaults() -> None:
    """Remove, at startup, the platform rows earlier starts stored as defaults
    (D-1667). The start stores nothing.

    Bound here, not on the published `settings_admin` manifest: an adopter that
    composes the module must not silently gain NULL-tenant platform writes at
    boot. Gated like every seed on `SEED_ON_STARTUP`, skipped when the module is
    disabled, run off the event loop, and DEFERRED, NON-FATAL exactly like the
    kernel's own seed dispatch: an unreachable database never stops the app
    serving (`/health` stays DB-free) and the next boot retries.
    """
    if "settings_admin" in _DISABLED_MODULES or not settings.seed_on_startup:
        return
    try:
        await asyncio.to_thread(clear_stored_defaults)
    except Exception as exc:  # seed failure never downs startup
        logger.warning("Module settings_admin seed skipped: %s", exc)


def _request_evidence() -> RequestEvidenceConfigurationV1 | None:
    """The proxies this deployment states in TRUSTED_PROXY_NETWORKS; none stated
    leaves request evidence off, and production then refuses to start."""
    declared = settings.trusted_proxy_networks.strip()
    if not declared:
        return None
    return RequestEvidenceConfigurationV1(
        trusted_proxies=TrustedProxyPolicy.from_declaration(declared)
    )


assembly = ProductAssemblySpec(
    name="dotmac_starter_mt",
    migration_config=Path(__file__).resolve().parents[1] / "alembic.ini",
    # The reference product serves every API router and web surface its own
    # installed modules declare. Stated explicitly (never inferred) so a module
    # release that adds a surface is an informed decision here, not a silent
    # mount; a product that wants less lists (module, surface) pairs instead.
    surface_selection=SELECT_ALL,
    # A module that declares a list serves it on the kernel's list slot; the staff
    # workspace draws every such page.
    list_page_handler=list_page_handler,
    record_page_handler=record_page_handler,
    # The same tuple `alembic/env.py` installs; `create_app` resolves enabled
    # modules' `runtime_requires` through it.
    prerequisite_bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
    # `tenants` is the operator-plane API (`/platform/tenants`, guarded by
    # `require_platform_admin`); no other module may enter `/platform`.
    platform_api_modules=frozenset({"tenants"}),
    # The assembly's own features, plus every INSTALLED MODULE it composes.
    #
    # `dotmac_template_studio.module` is a `ModuleManifest`, not a
    # `FeatureManifest`, so it cannot go through `load_manifests` (which
    # isinstance-checks the latter) and must NOT go in `FEATURE_MODULES` —
    # that list is the assembly's own packages, and an architecture test holds
    # it byte-for-byte equal to the features independence contract. The
    # assembly importing a module directly is the legal direction; neither the
    # module nor `dotmac-ui` imports this assembly or one another.
    modules=[
        *load_manifests(FEATURE_MODULES),
        dotmac_settings_admin.module,
        dotmac_settings_admin.history.module,
        dotmac_template_studio.module,
        # Daily jobs run in a second process (`dotmac_durable_timers.run`).
        dotmac_durable_timers.manifest.module,
        dotmac_files.module,
        # The shared recycle bin; ticketing puts deleted tickets in it.
        dotmac_records.module,
        # Persons, companies and the customers among them: a ticket links to one.
        dotmac_party.manifest.module,
        dotmac_customers.manifest.module,
        # Customers take their numbers from a series; without it none opens.
        dotmac_numbering.manifest.module,
        dotmac_ticketing.screens.manifest.module,
        dotmac_staff_workspace.module,
        dotmac_brand_profiles.module,
        brand_pictures.module,
        reference_settings.module,
        # the screens of Place and Region, both the kernel's tables
        *places_modules(),
        calendar_module(),
    ],
    # ADR-0028: a selectable module's planes are DECLARED here, never inferred
    # from which prerequisites happen to be bound. This assembly is a tenant
    # product: organisations only.
    module_planes=(
        ModulePlaneSelection(
            module="brand_profiles",
            planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
        ModulePlaneSelection(module="ticketing", planes=(ModulePlane.TENANT,)),
        ModulePlaneSelection(module="durable_timers", planes=(ModulePlane.TENANT,)),
        ModulePlaneSelection(module="files", planes=(ModulePlane.TENANT,)),
        ModulePlaneSelection(module="numbering", planes=(ModulePlane.TENANT,)),
    ),
    providers={HEALTH_SINK_PROVIDER_KEY: LoggingHealthSink()},
    # Production does not start with an unlimited sign-in.
    startup_checks=(dotmac_staff_workspace.rate_limit_startup_check(),),
    startup_hooks=(_seed_setting_defaults,),
    web_enabled=settings.web_enabled,
    # Resolved from ENVIRONMENT at composition time, failing CLOSED: only the
    # enumerated development and test spellings publish. Unset, blank, a typo
    # and `staging` all resolve to production, which mounts no browser pages and
    # serves the OpenAPI document only behind the platform bearer guard.
    api_documentation=environment_api_documentation_policy(),
    ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
    web_facets=(
        WebFacetMount(
            code="staff_admin",
            url_prefix="/admin",
            # Jinja template declaration, not subprocess shell execution.
            shell=TemplateRef("layouts/admin.html"),  # nosec B604
            authentication_profile="tenant_staff_session",
            admission_permission="web.portal.staff.access",
            navigation_regions=(NavigationRegion("primary"),),
            entry_routes=(
                WebRouteRef("staff_workspace", "signin", "login_page"),
                WebRouteRef("staff_workspace", "signin", "login_submit"),
                WebRouteRef("staff_workspace", "signin", "logout"),
            ),
            login_route=WebRouteRef("staff_workspace", "signin", "login_page"),
            landing_route=_staff_landing_route(_DISABLED_MODULES),
            logout_route=WebRouteRef("staff_workspace", "signin", "logout"),
        ),
        WebFacetMount(
            code="platform_admin",
            url_prefix="/platform",
            # Jinja template declaration, not subprocess shell execution.
            shell=TemplateRef("layouts/platform.html"),  # nosec B604
            authentication_profile="platform_operator_session",
            navigation_regions=(NavigationRegion("primary"),),
            entry_routes=(
                WebRouteRef("kernel_platform", "control_plane", "login_form"),
                WebRouteRef("kernel_platform", "control_plane", "login_submit"),
            ),
            login_route=WebRouteRef("kernel_platform", "control_plane", "login_form"),
            landing_route=WebRouteRef("kernel_platform", "control_plane", "inventory"),
            logout_route=WebRouteRef("kernel_platform", "control_plane", "logout"),
        ),
    ),
    authentication_profiles=(
        AuthenticationProfileBinding(
            code="tenant_staff_session",
            provider=TENANT_COOKIE_AUTHENTICATION,
            session=BrowserSessionPolicy(cookie_name="access_token", cookie_path="/"),
            security_plane=BrowserSecurityPlane.TENANT,
        ),
        AuthenticationProfileBinding(
            code="platform_operator_session",
            provider=PLATFORM_COOKIE_AUTHENTICATION,
            session=BrowserSessionPolicy(
                cookie_name=PLATFORM_COOKIE, cookie_path="/platform"
            ),
            security_plane=BrowserSecurityPlane.PLATFORM,
        ),
    ),
    browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
    disabled_modules=_DISABLED_MODULES,
    packaged_static_dirs=(dotmac_ui.static_dir(),),
    # Template Studio declares its own namespaced package through its v2 web
    # surface. This legacy presentation-package slot now carries only the design
    # system's inert component data; every component is addressed
    # `dotmac_ui/components/...`.
    packaged_template_dirs=(dotmac_ui.template_dir(),),
    # Fixed cascade: product CSS (base.html), dotmac-ui defaults, then the
    # brand stylesheet that dotmac-brand-profiles serves.
    stylesheets=(dotmac_ui.stylesheet_url(), THEME_PATH),
    branding=dotmac_brand_profiles.brand_source(product_defaults=_product_brand()),
    public_route_paths=BRAND_PUBLIC_PATHS | LEGAL_PUBLIC_PATHS,
    request_evidence=_request_evidence(),
)

# What each role starts with is what the rights themselves state, the same as a
# new role row is given: no second list here. A right that no role should start
# with says so where it is declared (``held_by_nobody``); what a widened start
# would give is reviewed in ``test_permission_plan_adoption``.
_STARTS = start_grants(assembly.modules)
assembly = replace(
    assembly,
    role_definitions=tuple(
        RoleDefinition(code) for code in sorted({g.role_code for g in _STARTS})
    ),
    role_grant_profiles=(
        RoleGrantProfile(code="starter.admin", version=1, grants=_STARTS),
    ),
)
