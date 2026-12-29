"""`ProductAssemblySpec.surface_selection`: fail-closed assembly selection."""

from __future__ import annotations

import pytest
from dotmac_kernel import (
    SELECT_ALL,
    ModuleManifest,
    ProductAssemblySpec,
    SurfaceSelection,
    SurfaceSelectionError,
    TemplateRef,
    WebFacetMount,
    WebSurfaceContribution,
    create_app,
)
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.web_surfaces import RouteCompositionError, WebSurfaceError
from fastapi import APIRouter
from fastapi.routing import APIRoute

_DOCS = api_documentation_policy("development")


def _router(path: str, name: str) -> APIRouter:
    router = APIRouter()

    @router.get(path, name=name)
    def view() -> dict[str, bool]:
        return {"ok": True}

    return router


def _surface(code: str, facet: str = "customer") -> WebSurfaceContribution:
    return WebSurfaceContribution(
        code=code,
        facet=facet,
        routers=(_router(f"/pages/{code}", f"{code}_index"),),
        supported_ui_contract_versions=frozenset({1}),
    )


def _module(*surfaces: WebSurfaceContribution, api: bool = True) -> ModuleManifest:
    return ModuleManifest(
        code="demo",
        version="1.0.0",
        api_routers=(_router("/demo-api/ping", "demo_ping"),) if api else (),
        web_surfaces=surfaces,
    )


def _spec(module: ModuleManifest, **kwargs: object) -> ProductAssemblySpec:
    return ProductAssemblySpec(
        api_documentation=_DOCS,
        name="selection",
        modules=(module,),
        platform_surface_enabled=False,
        ui_contract_version=1,
        web_facets=(
            WebFacetMount(
                code="customer", url_prefix="/portal", shell=TemplateRef("base.html")
            ),
        ),
        **kwargs,  # type: ignore[arg-type]
    )


def _paths(app: object) -> set[str]:
    return {
        r.path
        for r in iter_effective_routes(app.routes)
        if isinstance(r.original, APIRoute)
    }


def test_no_selection_keeps_pre_selection_behaviour() -> None:
    app = create_app(_spec(_module(_surface("portal"), _surface("extra"))))
    assert {"/demo-api/ping", "/portal/pages/portal", "/portal/pages/extra"} <= _paths(
        app
    )


def test_select_all_is_explicit_and_mounts_everything() -> None:
    app = create_app(
        _spec(
            _module(_surface("portal"), _surface("extra")),
            surface_selection=SELECT_ALL,
        )
    )
    assert {"/demo-api/ping", "/portal/pages/portal", "/portal/pages/extra"} <= _paths(
        app
    )


def test_new_surface_is_not_mounted_without_selection() -> None:
    selection = SurfaceSelection(surfaces={("demo", "portal")}, api_routers={"demo"})
    before = create_app(_spec(_module(_surface("portal")), surface_selection=selection))
    # The module's next release adds a surface; the assembly's selection is unchanged.
    after = create_app(
        _spec(
            _module(_surface("portal"), _surface("extra")),
            surface_selection=selection,
        )
    )
    assert _paths(before) >= {"/demo-api/ping", "/portal/pages/portal"}
    assert _paths(after) == _paths(before)
    assert "/portal/pages/extra" not in _paths(after)


def test_unselected_surface_does_not_even_need_a_facet() -> None:
    """A new release targeting a facet this assembly lacks stays inert."""
    module = _module(_surface("portal"), _surface("staffonly", facet="staff_admin"))
    selection = SurfaceSelection(surfaces={("demo", "portal")}, api_routers={"demo"})
    app = create_app(_spec(module, surface_selection=selection))
    assert "/portal/pages/staffonly" not in _paths(app)
    # ...whereas without a selection the unknown facet refuses the boot.
    with pytest.raises(WebSurfaceError):
        create_app(_spec(module))


def test_unselected_api_routers_are_not_mounted() -> None:
    selection = SurfaceSelection(surfaces={("demo", "portal")})
    app = create_app(_spec(_module(_surface("portal")), surface_selection=selection))
    assert "/demo-api/ping" not in _paths(app)
    assert "/portal/pages/portal" in _paths(app)


def test_empty_selection_mounts_nothing_of_the_module() -> None:
    app = create_app(
        _spec(_module(_surface("portal")), surface_selection=SurfaceSelection())
    )
    assert not _paths(app) & {"/demo-api/ping", "/portal/pages/portal"}


@pytest.mark.parametrize(
    "selection",
    [
        SurfaceSelection(surfaces={("ghost", "portal")}),
        SurfaceSelection(surfaces={("demo", "ghost")}),
        SurfaceSelection(api_routers={"ghost"}),
    ],
)
def test_selection_naming_an_absent_declaration_refuses_boot(
    selection: SurfaceSelection,
) -> None:
    with pytest.raises(SurfaceSelectionError, match="absent"):
        create_app(_spec(_module(_surface("portal")), surface_selection=selection))


def test_api_selection_of_a_module_without_routers_is_refused() -> None:
    with pytest.raises(SurfaceSelectionError, match="declares none"):
        create_app(
            _spec(
                _module(_surface("portal"), api=False),
                surface_selection=SurfaceSelection(api_routers={"demo"}),
            )
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"surfaces": [("demo",)]},
        {"surfaces": [("demo", "")]},
        {"surfaces": [("a", "b"), ("a", "b")]},
        {"api_routers": ["a", "a"]},
        {"api_routers": [""]},
        {"select_all": True, "api_routers": ["a"]},
    ],
)
def test_malformed_selection_is_refused(kwargs: dict[str, object]) -> None:
    with pytest.raises(SurfaceSelectionError):
        SurfaceSelection(**kwargs)  # type: ignore[arg-type]


def test_spec_rejects_a_non_selection() -> None:
    with pytest.raises(TypeError):
        ProductAssemblySpec(
            api_documentation=_DOCS,
            name="x",
            surface_selection="all",  # type: ignore[arg-type]
        )


def _legacy_module() -> ModuleManifest:
    return ModuleManifest(
        code="old", version="1.0.0", web_routers=(_router("/old", "old_index"),)
    )


def test_legacy_routers_mount_only_when_legacy_is_selected() -> None:
    module = _legacy_module()
    assert module.contract_version == 1 and module.web_routers

    unselected = SurfaceSelection(surfaces={("demo", "portal")})
    assert unselected.unselected([module]) == ("old/legacy",)
    (reduced,) = unselected.apply([module])
    assert reduced.web_routers == () and reduced.nav == ()

    selected = SurfaceSelection(surfaces={("old", "legacy")})
    assert selected.unselected([module]) == ()
    (kept,) = selected.apply([module])
    assert tuple(kept.web_routers) == tuple(module.web_routers)
    selected.validate_against([module])


def test_legacy_is_valid_only_for_a_module_that_has_web_routers() -> None:
    with pytest.raises(SurfaceSelectionError, match="no contract-1 web_routers"):
        SurfaceSelection(surfaces={("demo", "legacy")}).validate_against(
            [_module(_surface("portal"))]
        )


def test_select_all_keeps_legacy_routers() -> None:
    module = _legacy_module()
    (kept,) = SELECT_ALL.apply([module])
    assert tuple(kept.web_routers) == tuple(module.web_routers)


def test_empty_v2_route_path_is_refused() -> None:
    router = APIRouter()

    @router.get("", name="blank")
    def blank() -> dict[str, bool]:
        return {"ok": True}

    surface = WebSurfaceContribution(
        code="blank",
        facet="customer",
        routers=(router,),
        supported_ui_contract_versions=frozenset({1}),
    )
    with pytest.raises(RouteCompositionError, match="empty path"):
        create_app(_spec(_module(surface), surface_selection=SELECT_ALL))


def test_surface_route_under_a_reserved_root_is_refused() -> None:
    for root in ("/health", "/docs", "/static/x", "/api/v1/x"):
        router = APIRouter()

        @router.get(root, name="reserved")
        def reserved() -> dict[str, bool]:
            return {"ok": True}

        surface = WebSurfaceContribution(
            code="reserved",
            facet="root",
            routers=(router,),
            supported_ui_contract_versions=frozenset({1}),
        )
        spec = ProductAssemblySpec(
            api_documentation=_DOCS,
            name="reserved",
            modules=(_module(surface, api=False),),
            platform_surface_enabled=False,
            ui_contract_version=1,
            web_facets=(
                WebFacetMount(
                    code="root", url_prefix="/", shell=TemplateRef("base.html")
                ),
            ),
            surface_selection=SELECT_ALL,
        )
        with pytest.raises(ValueError, match="reserved|mounted twice"):
            create_app(spec)


def test_api_route_twin_of_a_surface_route_is_refused() -> None:
    surface = _surface("portal")
    module = ModuleManifest(
        code="demo",
        version="1.0.0",
        api_routers=(_router("/pages/portal", "api_twin"),),
        web_surfaces=(surface,),
    )
    spec = ProductAssemblySpec(
        api_documentation=_DOCS,
        name="twin",
        modules=(module,),
        platform_surface_enabled=False,
        ui_contract_version=1,
        web_facets=(
            WebFacetMount(
                code="customer", url_prefix="/", shell=TemplateRef("base.html")
            ),
        ),
        surface_selection=SELECT_ALL,
    )
    with pytest.raises(ValueError, match="mounted twice|claimed by"):
        create_app(spec)


def test_a_v2_surface_cannot_be_called_legacy() -> None:
    surface = _surface("legacy")
    with pytest.raises(WebSurfaceError, match="reserved"):
        create_app(_spec(_module(surface), surface_selection=SELECT_ALL))


def test_no_selection_is_fatal_in_production_and_a_warning_elsewhere() -> None:
    from dotmac_kernel.app_factory import _note_absent_surface_selection

    with pytest.raises(ValueError, match="sets no surface_selection"):
        _note_absent_surface_selection("x", production=True)
    _note_absent_surface_selection("x", production=False)


def test_module_api_route_under_a_kernel_owned_root_is_refused() -> None:
    module = ModuleManifest(
        code="demo",
        version="1.0.0",
        api_routers=(_router("/static/steal", "steal"),),
    )
    with pytest.raises(ValueError, match="kernel-owned root"):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS,
                name="api-reserved",
                modules=(module,),
                platform_surface_enabled=False,
                surface_selection=SELECT_ALL,
            )
        )


# --- /platform is the operator plane: module APIs enter by declaration only ---


def _platform_module(
    path: str, *, guarded: bool = True, code: str = "ops", name: str = "ops_view"
) -> ModuleManifest:
    from dotmac_kernel.platform_auth import require_platform_admin
    from fastapi import Depends

    router = APIRouter(
        dependencies=[Depends(require_platform_admin)] if guarded else []
    )

    @router.get(path, name=name)
    def view() -> dict[str, bool]:
        return {"ok": True}

    return ModuleManifest(code=code, version="1.0.0", api_routers=(router,))


def _platform_spec(module: ModuleManifest, **kwargs: object) -> ProductAssemblySpec:
    return ProductAssemblySpec(
        api_documentation=_DOCS,
        name="platform-api",
        modules=(module,),
        web_enabled=False,
        surface_selection=SELECT_ALL,
        **kwargs,  # type: ignore[arg-type]
    )


def test_listed_guarded_module_may_serve_under_platform() -> None:
    spec = _platform_spec(
        _platform_module("/platform/ops/items"),
        platform_api_modules=frozenset({"ops"}),
    )
    assert "/platform/ops/items" in _paths(create_app(spec))


def test_unlisted_module_under_platform_is_refused() -> None:
    with pytest.raises(ValueError, match="platform_api_modules"):
        create_app(_platform_spec(_platform_module("/platform/ops/items")))


def test_unlisted_module_wildcard_takeover_of_platform_is_refused() -> None:
    with pytest.raises(ValueError, match="platform_api_modules"):
        create_app(_platform_spec(_platform_module("/platform/{anything}")))


def test_listed_module_without_platform_admin_guard_is_refused() -> None:
    spec = _platform_spec(
        _platform_module("/platform/ops/items", guarded=False),
        platform_api_modules=frozenset({"ops"}),
    )
    with pytest.raises(ValueError, match="without require_platform_admin"):
        create_app(spec)


@pytest.mark.parametrize("path", ["/platform/{x}", "/platform/auth/extra", "/platform"])
def test_listed_module_must_use_a_static_free_first_segment(path: str) -> None:
    spec = _platform_spec(
        _platform_module(path), platform_api_modules=frozenset({"ops"})
    )
    with pytest.raises(ValueError, match="static segment"):
        create_app(spec)


def test_platform_api_modules_must_name_installed_modules() -> None:
    spec = _platform_spec(
        _platform_module("/platform/ops/items"),
        platform_api_modules=frozenset({"nope"}),
    )
    with pytest.raises(ValueError, match="not installed"):
        create_app(spec)


def test_module_api_route_named_like_a_surface_cannot_skip_the_root_check() -> None:
    module = ModuleManifest(
        code="demo",
        version="1.0.0",
        api_routers=(
            _router(
                "/static/steal", "web:platform_admin:kernel_platform:control_plane:x"
            ),
        ),
    )
    with pytest.raises(ValueError, match=r"kernel-owned root|named like a browser"):
        create_app(
            ProductAssemblySpec(
                api_documentation=_DOCS,
                name="api-named-web",
                modules=(module,),
                platform_surface_enabled=False,
                surface_selection=SELECT_ALL,
            )
        )


def test_create_app_refuses_no_selection_in_production(monkeypatch) -> None:
    from dotmac_kernel import app_factory

    monkeypatch.setattr(app_factory.settings, "environment", "production")
    spec = ProductAssemblySpec(
        api_documentation=_DOCS,
        name="no-selection",
        modules=(_module(api=True),),
        platform_surface_enabled=False,
        web_enabled=False,
    )
    with pytest.raises(ValueError, match="sets no surface_selection"):
        create_app(spec)


def test_a_plain_starlette_route_in_module_api_routers_is_refused() -> None:
    from starlette.responses import PlainTextResponse

    router = APIRouter()
    router.add_route(
        "/platform/{x}", lambda request: PlainTextResponse("x"), methods=["GET", "POST"]
    )
    module = ModuleManifest(code="sneaky", version="1.0.0", api_routers=(router,))
    with pytest.raises(ValueError, match="only FastAPI APIRoutes"):
        create_app(_platform_spec(module))


@pytest.mark.parametrize("path", ["/platform/login", "/platform/flags/x"])
def test_listed_module_cannot_take_a_kernel_platform_surface_path(path: str) -> None:
    spec = ProductAssemblySpec(
        api_documentation=_DOCS,
        name="platform-web",
        modules=(_platform_module(path),),
        surface_selection=SELECT_ALL,
        platform_api_modules=frozenset({"ops"}),
    )
    with pytest.raises(ValueError, match="route composition refused"):
        create_app(spec)


def test_only_the_built_in_surface_is_exempt_from_the_platform_root() -> None:
    from dotmac_kernel.app_factory import _validate_route_collisions
    from fastapi import FastAPI

    built_in = "web:platform_admin:kernel_platform:control_plane:"
    legacy = "web:staff_admin:old:legacy:"

    def app_with(legacy_path: str) -> FastAPI:
        app = FastAPI()
        app.add_api_route(
            "/platform/login", lambda: None, methods=["GET"], name=f"{built_in}login"
        )
        app.add_api_route(legacy_path, lambda: None, methods=["GET"], name=f"{legacy}x")
        return app

    def check(app: FastAPI) -> None:
        _validate_route_collisions(
            app,
            platform_enabled=True,
            exempt_prefixes=(built_in, legacy),
            built_in_prefixes=(built_in,),
            module_api_keys={},
        )

    with pytest.raises(ValueError, match="reserved root"):
        check(app_with("/platform/{x}"))
    check(app_with("/api/x"))
