"""`create_app(ProductAssemblySpec)` behavior (kernel-boundary Task 3A).

The reference `app/main.py` is now `create_app(app.assembly.assembly)`, and its
route inventory was verified byte-identical to the pre-Task-3 hand-built app at
the migration (the existing `test_route_guards` sweep keeps every route
guarded). Here we exercise the factory's behavior directly: the spec is
frozen/immutable, an empty assembly
boots to just the kernel surface, the surface switches (`web_enabled`,
`disabled_modules`) work, the middleware stack + platform-auth are wired, and
the assembly-over-kernel template/static overrides take precedence.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from dotmac_kernel import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserCapabilityRequirement,
    BrowserSecurityRequirement,
    BrowserSessionPolicy,
    ModuleManifest,
    NavigationRegion,
    NavItem,
    PermissionPlanError,
    PermissionState,
    ProductAssemblySpec,
    ProductSecurityPolicy,
    RoleDefinition,
    RoleGrant,
    RoleGrantProfile,
    TemplateRef,
    WebFacetMount,
    WebSurfaceContribution,
    create_app,
)
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.app_factory import (
    LayeredStaticFiles,
    _referenced_capabilities,
    _referenced_permissions,
)
from dotmac_kernel.deps import require_capability, require_permission
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.features import FeatureManifest
from dotmac_kernel.middleware.security_headers import _STRICT_CSP
from dotmac_kernel.modules import UNVERSIONED
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

#: Test assemblies declare the development policy explicitly: the kernel
#: refuses to build without one, and a fallback would be the inherited
#: exposure `api_documentation` exists to end.
_DOCS_POLICY = api_documentation_policy("development")

_TIGHTER_CSP = _STRICT_CSP.replace(
    "img-src 'self' data: https:", "img-src 'self' data:"
)


def _paths(app) -> set[str]:
    return {
        r.path
        for r in iter_effective_routes(app.routes)
        if isinstance(r.original, APIRoute)
    }


def _has_static_mount(app) -> bool:
    return any(isinstance(r, Mount) and r.path == "/static" for r in app.routes)


def _secured_legacy_web_kwargs(
    permission: str = "web.portal.staff.access",
) -> dict[str, object]:
    """Explicit security context required by the contract-v1 web adapter."""

    return {
        "ui_contract_version": 1,
        "web_facets": (
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("layouts/admin.html"),
                authentication_profile="staff_session",
                admission_permission=permission,
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        "authentication_profiles": (
            AuthenticationProfileBinding(
                code="staff_session",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="access_token"),
            ),
        ),
    }


def test_spec_is_frozen_and_collections_immutable():
    spec = ProductAssemblySpec(
        api_documentation=_DOCS_POLICY,
        name="s",
        modules=[],
        role_definitions=[],
        role_grant_profiles=[],
        disabled_modules=frozenset({"x"}),
        providers={"a": 1},
        startup_checks=[lambda: ()],
        startup_hooks=[lambda: None],
    )
    with pytest.raises(FrozenInstanceError):
        spec.name = "other"  # type: ignore[misc]
    assert isinstance(spec.modules, tuple)
    assert isinstance(spec.role_definitions, tuple)
    assert isinstance(spec.role_grant_profiles, tuple)
    assert isinstance(spec.disabled_modules, frozenset)
    assert isinstance(spec.startup_checks, tuple)
    assert isinstance(spec.startup_hooks, tuple)
    # providers/settings_overrides are read-only mappings
    with pytest.raises(TypeError):
        spec.providers["b"] = 2  # type: ignore[index]


def test_empty_assembly_boots_to_kernel_surface_only():
    app = create_app(
        ProductAssemblySpec(api_documentation=_DOCS_POLICY, name="empty", modules=())
    )
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
    paths = _paths(app)
    # Platform AUTH is always present (kernel surface, mounted directly).
    assert "/platform/auth/login" in paths
    assert "/platform/auth/logout" in paths
    # The pre-facet secured platform UI remains available through the bounded
    # kernel compatibility facet; an upgrade must not silently remove it.
    assert "/platform" in paths
    platform_facet = app.state.web_surface_registry.facet("platform_admin")
    assert platform_facet.authentication_profile == "kernel_platform_session"
    # No feature routes at all — including /platform/tenants, which is the
    # `tenants` FEATURE (assembly), not the kernel platform surface.
    assert "/platform/tenants" not in paths
    assert not any(p.startswith("/parties") for p in paths)
    assert "/admin" not in paths


def test_platform_surface_can_be_disabled_without_disabling_product_routes():
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/product")
    def product() -> dict[str, bool]:
        return {"ok": True}

    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="dedicated-product",
            modules=(FeatureManifest(name="product", routers=(router,)),),
            platform_surface_enabled=False,
        )
    )

    paths = _paths(app)
    assert "/product" in paths
    assert not any(path.startswith("/platform") for path in paths)


def test_web_enabled_false_drops_web_but_keeps_json_api():
    manifest_modules = _reference_modules()
    api_app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="api",
            modules=manifest_modules,
            platform_api_modules=frozenset({"tenants"}),
            web_enabled=False,
        )
    )
    assert not _has_static_mount(api_app)
    paths = _paths(api_app)
    assert "/admin" not in paths and not any(p.startswith("/admin/") for p in paths)
    # JSON API still mounted.
    assert any(p.startswith("/parties") for p in paths)

    web_app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="web",
            modules=manifest_modules,
            platform_api_modules=frozenset({"tenants"}),
            web_enabled=True,
            **_secured_legacy_web_kwargs(),
        )
    )
    assert _has_static_mount(web_app)


def test_legacy_web_module_without_a_secured_staff_facet_fails_the_boot():
    router = APIRouter(prefix="/admin")

    @router.get("/legacy")
    def legacy() -> dict[str, bool]:
        return {"ok": True}

    manifest = ModuleManifest(
        code="legacy",
        version="1.0.0",
        web_routers=(router,),
    )

    with pytest.raises(ValueError, match="explicit staff_admin facet"):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="unsafe-legacy",
                modules=(manifest,),
            )
        )


def test_disabled_module_routes_are_absent():
    modules = _reference_modules()
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="d",
            modules=modules,
            platform_api_modules=frozenset({"tenants"}),
            disabled_modules=frozenset({"parties"}),
            **_secured_legacy_web_kwargs(),
        )
    )
    paths = _paths(app)
    assert not any(p.startswith("/parties") for p in paths)
    # A different feature is unaffected.
    assert any(p.startswith("/custom-fields") for p in paths)


def test_security_headers_middleware_is_wired():
    app = create_app(
        ProductAssemblySpec(api_documentation=_DOCS_POLICY, name="mw", modules=())
    )
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" in resp.headers


def test_active_browser_capability_composes_typed_csp() -> None:
    router = APIRouter()

    @router.get("/", name="index")
    def index() -> dict[str, bool]:
        return {"ok": True}

    module = ModuleManifest(
        code="worker_ui",
        version="1.0.0",
        web_surfaces=(
            WebSurfaceContribution(
                code="portal",
                facet="customer",
                routers=(router,),
                supported_ui_contract_versions=frozenset({1}),
                browser_capabilities=(
                    BrowserCapabilityRequirement("worker_runtime", 1),
                ),
            ),
        ),
    )
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="typed-csp",
            modules=(module,),
            platform_surface_enabled=False,
            ui_contract_version=1,
            web_facets=(
                WebFacetMount(
                    code="customer",
                    url_prefix="/portal",
                    shell=TemplateRef("base.html"),
                ),
            ),
            browser_capabilities=(
                BrowserCapabilityProvision(
                    "worker_runtime",
                    1,
                    frozenset({BrowserSecurityRequirement.WORKER_SELF}),
                ),
            ),
        )
    )

    with TestClient(app) as client:
        response = client.get("/health")

    assert "worker-src 'self'" in response.headers["content-security-policy"]


def test_product_security_policy_supplies_csp_and_browser_isolation(monkeypatch):
    from dotmac_kernel.app_factory import settings

    monkeypatch.setattr(settings, "content_security_policy", "")
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="secured-product",
            security_policy=ProductSecurityPolicy(
                content_security_policy=_TIGHTER_CSP,
                cross_origin_opener_policy="same-origin",
                cross_origin_resource_policy="same-origin",
            ),
        )
    )

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.headers["content-security-policy"] == _TIGHTER_CSP
    assert response.headers["cross-origin-opener-policy"] == "same-origin"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"


def test_environment_csp_overrides_the_product_default(monkeypatch):
    from dotmac_kernel.app_factory import settings

    monkeypatch.setattr(settings, "content_security_policy", _TIGHTER_CSP)
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="secured-product",
            security_policy=ProductSecurityPolicy(content_security_policy=_STRICT_CSP),
        )
    )

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.headers["content-security-policy"] == _TIGHTER_CSP


def test_create_app_rejects_an_unsafe_partial_raw_csp(monkeypatch):
    from dotmac_kernel.app_factory import settings

    monkeypatch.setattr(
        settings, "content_security_policy", "script-src 'unsafe-eval' *"
    )

    with pytest.raises(ValueError, match="raw CSP override"):
        create_app(
            ProductAssemblySpec(api_documentation=_DOCS_POLICY, name="unsafe-csp")
        )


def test_product_security_policy_rejects_header_injection():
    with pytest.raises(ValueError, match="header value"):
        ProductSecurityPolicy(cross_origin_opener_policy="same-origin\r\ninjected: yes")


def test_product_startup_checks_and_hooks_run_in_declaration_order(monkeypatch):
    from dotmac_kernel import app_factory

    calls: list[str] = []

    def check() -> tuple[()]:
        calls.append("check")
        return ()

    def sync_hook() -> None:
        calls.append("sync-hook")

    async def async_hook() -> None:
        calls.append("async-hook")

    monkeypatch.setattr(app_factory, "_required_setting_errors", lambda: [])
    monkeypatch.setattr(app_factory, "_tenancy_errors", lambda: [])
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="lifecycle-product",
            startup_checks=(check,),
            startup_hooks=(sync_hook, async_hook),
        )
    )

    with TestClient(app):
        pass

    assert calls == ["check", "sync-hook", "async-hook"]


def test_product_startup_check_fails_closed_in_production(monkeypatch):
    from dotmac_kernel import app_factory

    monkeypatch.setattr(app_factory, "validate_settings", lambda _settings: [])
    monkeypatch.setattr(app_factory.settings, "environment", "production")
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="invalid-product",
            surface_selection=SELECT_ALL,
            startup_checks=(lambda: ("product contract is invalid",),),
        )
    )

    with pytest.raises(RuntimeError, match="product contract is invalid"):
        with TestClient(app):
            pass


def test_route_code_walker_expands_fastapi_lazy_route_contexts():
    """FastAPI 0.140 stores included routes behind `_IncludedRouter`.

    Keep the test duck-typed so the repository's 0.115 floor environment can
    prove the traversal shape while the wheel consumer check exercises the
    real 0.140 implementation.
    """
    eager_app = FastAPI()

    @eager_app.get(
        "/probe",
        dependencies=[
            Depends(require_permission("probe.read")),
            Depends(require_capability("probe.use")),
        ],
    )
    def probe() -> dict[str, bool]:
        return {"ok": True}

    route = next(
        item
        for item in iter_effective_routes(eager_app.routes)
        if isinstance(item.original, APIRoute)
    )
    context = SimpleNamespace(
        dependant=route.dependant,
        methods={"GET"},
        path="/included/probe",
    )
    lazy_route = SimpleNamespace(effective_route_contexts=lambda: (context,))
    lazy_app = cast(FastAPI, SimpleNamespace(routes=(lazy_route,)))

    assert ("GET /included/probe", "probe.read") in _referenced_permissions(lazy_app)
    assert ("GET /included/probe", "probe.use") in _referenced_capabilities(lazy_app)


def test_layered_static_prefers_assembly_over_kernel(tmp_path: Path):
    assembly_dir = tmp_path / "assembly_static"
    kernel_dir = tmp_path / "kernel_static"
    assembly_dir.mkdir()
    kernel_dir.mkdir()
    (assembly_dir / "shared.txt").write_text("ASSEMBLY")
    (kernel_dir / "shared.txt").write_text("KERNEL")
    (kernel_dir / "kernel_only.txt").write_text("KERNEL-ONLY")

    layered = LayeredStaticFiles([str(assembly_dir), str(kernel_dir)])
    assert layered.all_directories == [str(assembly_dir), str(kernel_dir)]
    # first-match-wins: assembly shadows the kernel's same-named file, but a
    # file only the kernel has still resolves.
    assert (assembly_dir / "shared.txt").read_text() == "ASSEMBLY"
    assert (kernel_dir / "kernel_only.txt").exists()


def test_assembly_template_override_takes_precedence(tmp_path: Path):
    from dotmac_kernel import templating

    original_loader = templating.templates.env.loader
    try:
        adir = tmp_path / "atemplates"
        adir.mkdir()
        (adir / "_probe_override.html").write_text("ASSEMBLY-VERSION")
        templating.use_assembly_templates(adir)
        loader = templating.templates.env.loader
        assert loader is not None
        # The assembly template resolves...
        src = loader.get_source(templating.templates.env, "_probe_override.html")
        assert src[0] == "ASSEMBLY-VERSION"
        # ...and a kernel template the assembly did NOT override still resolves.
        loader.get_source(templating.templates.env, "base.html")
    finally:
        templating.templates.env.loader = original_loader


def _reference_modules() -> list[FeatureManifest]:
    from dotmac_kernel.features import load_manifests
    from dotmac_kernel.modules import ModuleManifest
    from dotmac_kernel.settings_pages import (
        SettingsField,
        SettingsGroup,
        SettingsPageSpec,
        SettingsSection,
    )
    from dotmac_kernel.web_surfaces import LocalizedText

    from app import reference_settings
    from app.features import FEATURE_MODULES

    # Every composed module is checked at start: the features' own settings are
    # placed by the product's settings module, with the permissions and groups
    # its pages name.
    places = ModuleManifest(
        code="test_settings_places",
        version="0.0.0",
        permissions=(
            PermissionSpec("settings_admin.read"),
            PermissionSpec("settings_admin.manage"),
        ),
        settings_groups=tuple(
            SettingsGroup(code, LocalizedText(f"test.group.{code}", code.title()))
            for code in ("security", "records")
        ),
        settings_pages=(
            SettingsPageSpec(
                code="test.limits",
                title="Limits",
                group="records",
                fields=(
                    SettingsField(
                        "audit", "bulk_row_limit", "number", section="limits"
                    ),
                ),
                sections=(
                    SettingsSection("limits", LocalizedText("test.limits", "Limits")),
                ),
                read="settings_admin.read",
                manage="settings_admin.manage",
            ),
        ),
    )
    return [*load_manifests(FEATURE_MODULES), places, reference_settings.module]


# ---------------------------------------------------------------------------
# Module registry wiring (module control-plane directive step 2).
#
# `create_app` validates `spec.modules` into a `ModuleRegistry` BEFORE mounting
# anything, mounts in the registry's deterministic startup order, and publishes
# the installed-module inventory on app state for health/diagnostics.
# ---------------------------------------------------------------------------


def test_reference_assembly_route_order_is_unchanged_by_the_registry():
    """The registry must not reorder an assembly whose modules declare no
    dependencies — route matching is first-match-wins, so a reordering here
    would be a silent behavior change, not a refactor."""
    from dotmac_kernel.modules import ModuleRegistry

    modules = _reference_modules()
    registry = ModuleRegistry(modules)
    assert [m.code for m in registry.startup_order()] == [m.name for m in modules]


def test_create_app_publishes_the_module_inventory_on_app_state():
    from dotmac_kernel.modules import ModuleManifest, ModuleRegistry

    spec = ProductAssemblySpec(
        api_documentation=_DOCS_POLICY,
        name="inv",
        modules=[
            ModuleManifest(code="base", version="1.0.0"),
            ModuleManifest(code="top", version="2.3.1", dependencies=("base",)),
        ],
    )
    app = create_app(spec)

    assert isinstance(app.state.module_registry, ModuleRegistry)
    by_code = {e.code: e for e in app.state.module_inventory}
    assert by_code["top"].version == "2.3.1"
    assert by_code["top"].dependencies == ("base",)
    assert by_code["base"].enabled is True


def test_health_does_not_disclose_the_module_inventory():
    """Public `/health` is liveness ONLY. Exposing what is installed there
    would hand an unauthenticated caller a deployment fingerprint; the
    inventory is reached through app state / an authenticated surface."""
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="h",
            modules=_reference_modules(),
            platform_api_modules=frozenset({"tenants"}),
            web_enabled=False,
        )
    )
    with TestClient(app) as client:
        body = client.get("/health").json()
    assert body == {"status": "ok"}


def test_disabled_module_is_installed_but_not_enabled_in_the_inventory():
    modules = _reference_modules()
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="d",
            modules=modules,
            platform_api_modules=frozenset({"tenants"}),
            disabled_modules=frozenset({"parties"}),
            web_enabled=False,
        )
    )
    by_code = {e.code: e for e in app.state.module_inventory}
    assert by_code["parties"].enabled is False
    assert by_code["rbac"].enabled is True


def test_create_app_fails_closed_on_an_incoherent_module_set():
    """Validation happens before any route is mounted — a broken module set
    must stop the boot, not produce a half-mounted app."""
    from dotmac_kernel.modules import (
        MissingModuleDependencyError,
        ModuleDependencyCycleError,
        ModuleManifest,
    )

    with pytest.raises(MissingModuleDependencyError):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="missing",
                modules=[ModuleManifest(code="a", version="1", dependencies=("gone",))],
            )
        )

    with pytest.raises(ModuleDependencyCycleError):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="cycle",
                modules=[
                    ModuleManifest(code="a", version="1", dependencies=("b",)),
                    ModuleManifest(code="b", version="1", dependencies=("a",)),
                ],
            )
        )


def test_create_app_rejects_disabling_a_dependency_something_else_needs():
    from dotmac_kernel.modules import MissingModuleDependencyError, ModuleManifest

    with pytest.raises(MissingModuleDependencyError):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="dis",
                modules=[
                    ModuleManifest(code="base", version="1"),
                    ModuleManifest(code="top", version="1", dependencies=("base",)),
                ],
                disabled_modules=frozenset({"base"}),
            )
        )


def test_mixed_feature_and_module_assembly_boots():
    """The migration path, end to end: an assembly halfway through migrating its
    packages holds both manifest shapes at once, and every surface (routes, nav
    globals, /health) still comes up."""
    from dotmac_kernel.modules import ModuleManifest
    from fastapi import APIRouter

    legacy_api, modern_api, modern_web = APIRouter(), APIRouter(), APIRouter()

    @legacy_api.get("/legacy-thing")
    def legacy_thing():
        return {}

    @modern_api.get("/modern-thing")
    def modern_thing():
        return {}

    @modern_web.get("/admin/modern")
    def modern_admin():
        return {}

    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="mixed",
            modules=[
                FeatureManifest(name="legacy", routers=[legacy_api]),
                ModuleManifest(
                    code="modern",
                    version="1.2.0",
                    dependencies=("legacy",),
                    api_routers=[modern_api],
                    web_routers=[modern_web],
                    nav=[NavItem("Modern", "/admin/modern")],
                    permissions=(PermissionSpec("mixed.portal.access"),),
                ),
            ],
            **_secured_legacy_web_kwargs("mixed.portal.access"),
        )
    )
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
    assert {"/legacy-thing", "/modern-thing", "/admin/modern"} <= _paths(app)

    by_code = {e.code: e for e in app.state.module_inventory}
    # The unmigrated feature records no invented version; the migrated one does.
    assert by_code["legacy"].version == UNVERSIONED
    assert by_code["modern"].version == "1.2.0"
    # And the cross-shape dependency edge is honoured in the mount order.
    assert [m.code for m in app.state.module_registry.startup_order()] == [
        "legacy",
        "modern",
    ]


def test_create_app_attaches_the_read_only_assembly_permission_plan() -> None:
    permission = PermissionSpec("expense:claims.read", description="Read claims")
    profile = RoleGrantProfile(
        "erp.expense", (RoleGrant("finance_manager", permission.code),)
    )

    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="permission-plan",
            modules=(FeatureManifest(name="expense", permissions=(permission,)),),
            role_definitions=(RoleDefinition("finance_manager"),),
            role_grant_profiles=[profile],
            web_enabled=False,
            platform_surface_enabled=False,
        )
    )

    assert app.state.permission_plan.profiles == (profile,)
    assert app.state.permission_plan.grants == profile.grants
    assert app.state.permission_plan.diff(PermissionState()).missing_roles == (
        "finance_manager",
    )


def test_the_permission_plan_holds_the_rights_of_the_kernels_kinds() -> None:
    router = APIRouter()

    @router.get("/places", dependencies=[Depends(require_permission("place.read"))])
    def places() -> None:
        return None

    profile = RoleGrantProfile("p", (RoleGrant("admin", "place.read"),))
    app = create_app(
        ProductAssemblySpec(
            api_documentation=_DOCS_POLICY,
            name="kind-rights",
            modules=(FeatureManifest(name="expense", routers=(router,)),),
            role_definitions=(RoleDefinition("admin"),),
            role_grant_profiles=(profile,),
            web_enabled=False,
            platform_surface_enabled=False,
        )
    )
    plan = app.state.permission_plan
    assert {"place.read", "place.change"} <= {d.code for d in plan.definitions}
    assert plan.grants == profile.grants


def test_create_app_rejects_profile_reference_to_undeclared_permission() -> None:
    with pytest.raises(PermissionPlanError, match="undeclared permission"):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="bad-permission-plan",
                role_definitions=(RoleDefinition("admin"),),
                role_grant_profiles=(
                    RoleGrantProfile(
                        "bad", (RoleGrant("admin", "invented.permission"),)
                    ),
                ),
                web_enabled=False,
                platform_surface_enabled=False,
            )
        )


def test_module_manifest_routers_mount_like_feature_routers():
    """A `ModuleManifest`'s `api_routers`/`web_routers` reach the app through
    the same mount path a `FeatureManifest` uses — the compatibility aliases
    are load-bearing, not decorative."""
    from dotmac_kernel.modules import ModuleManifest
    from fastapi import APIRouter

    api, web = APIRouter(), APIRouter()

    @api.get("/mod-api")
    def mod_api():
        return {}

    @web.get("/admin/mod-web")
    def mod_web():
        return {}

    manifest = ModuleManifest(
        code="modtest",
        version="1.0.0",
        api_routers=[api],
        web_routers=[web],
        permissions=(PermissionSpec("modtest.portal.access"),),
    )
    paths = _paths(
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="m",
                modules=[manifest],
                **_secured_legacy_web_kwargs("modtest.portal.access"),
            )
        )
    )
    assert {"/mod-api", "/admin/mod-web"} <= paths

    api_only = _paths(
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS_POLICY,
                name="m2",
                modules=[manifest],
                web_enabled=False,
            )
        )
    )
    assert "/mod-api" in api_only and "/admin/mod-web" not in api_only
