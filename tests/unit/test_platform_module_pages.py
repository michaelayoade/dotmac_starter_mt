"""`ProductAssemblySpec.platform_web_modules`: which modules' pages may enter
`/platform`, and on what terms."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import (
    SELECT_ALL,
    ModuleManifest,
    ProductAssemblySpec,
    WebSurfaceContribution,
    create_app,
)
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.app_factory import _validate_route_collisions
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.config import settings
from dotmac_kernel.platform_auth import (
    require_platform_admin,
    require_platform_web_auth,
)
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

_DOCS = api_documentation_policy("development")


def _pages(*paths: str, code: str = "ops", facet: str = "platform_admin"):
    router = APIRouter()
    for index, path in enumerate(paths):

        def view() -> dict[str, bool]:
            return {"ok": True}

        def change() -> dict[str, bool]:
            return {"ok": True}

        router.get(path, name=f"view_{index}")(view)
        router.post(path, name=f"change_{index}", response_model=None)(change)
    return WebSurfaceContribution(
        code=f"{code}.pages",
        facet=facet,
        routers=(router,),
        supported_ui_contract_versions=frozenset({1}),
    )


def _module(*paths: str, code: str = "ops", **kwargs: object) -> ModuleManifest:
    return ModuleManifest(
        code=code,
        version="1.0.0",
        web_surfaces=(_pages(*paths, code=code),),
        **kwargs,  # type: ignore[arg-type]
    )


def _spec(*modules: ModuleManifest, listed: set[str], **kwargs: object):
    return ProductAssemblySpec(
        api_documentation=_DOCS,
        name="platform-pages",
        modules=modules,
        surface_selection=SELECT_ALL,
        platform_web_modules=frozenset(listed),
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_listed_module_page_is_served_behind_the_operator_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel.middleware.tenant import TenantResolverMiddleware

    # No database here: the operator plane resolves no organisation.
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda *args: None)
    app = create_app(_spec(_module("/ops/items"), listed={"ops"}))
    with TestClient(
        app,
        base_url=f"http://{settings.platform_root_domain}",
        follow_redirects=False,
    ) as client:
        assert client.get("/platform/ops/items").status_code in (302, 303)
        app.dependency_overrides[require_platform_web_auth] = lambda: SimpleNamespace(
            id="operator"
        )
        assert client.get("/platform/ops/items").json() == {"ok": True}
        # The form-token check stays on the changing route.
        assert client.post("/platform/ops/items").status_code == 403


def test_an_unlisted_module_page_is_refused() -> None:
    with pytest.raises(ValueError, match="platform_web_modules"):
        create_app(_spec(_module("/ops/items"), listed=set()))


def test_listing_the_api_does_not_list_the_pages() -> None:
    with pytest.raises(ValueError, match="platform_web_modules"):
        create_app(
            _spec(
                _module("/ops/items"),
                listed=set(),
                platform_api_modules=frozenset({"ops"}),
            )
        )


@pytest.mark.parametrize("installed", [False, True])
def test_a_listed_module_that_is_not_composed_stops_the_start(installed: bool) -> None:
    modules = (_module("/ops/items"),)
    extra: dict[str, object] = {}
    if installed:
        modules = (*modules, _module("/idle/items", code="idle"))
        extra["disabled_modules"] = frozenset({"idle"})
    with pytest.raises(ValueError, match="not composed: idle"):
        create_app(_spec(*modules, listed={"ops", "idle"}, **extra))


def test_the_list_needs_the_operator_plane() -> None:
    with pytest.raises(ValueError, match="needs platform_surface_enabled"):
        create_app(
            _spec(
                ModuleManifest(code="ops", version="1.0.0"),
                listed={"ops"},
                platform_surface_enabled=False,
            )
        )


def test_organisation_sign_in_is_refused_under_platform() -> None:
    from dotmac_kernel import TemplateRef, WebFacetMount
    from dotmac_kernel.permissions import PermissionSpec
    from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
    from dotmac_kernel.web_surfaces import (
        AuthenticationProfileBinding,
        BrowserSessionPolicy,
    )

    router = APIRouter()

    @router.get("/platform/ops/items", name="items")
    def items() -> dict[str, bool]:
        return {"ok": True}

    spec = _spec(
        ModuleManifest(
            code="ops",
            version="1.0.0",
            web_routers=(router,),
            permissions=(PermissionSpec(code="ops.read", description="Read"),),
        ),
        listed={"ops"},
        ui_contract_version=1,
        web_facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("base.html"),  # nosec B604
                authentication_profile="tenant",
                admission_permission="ops.read",
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="tenant",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="tenant_session"),
            ),
        ),
    )
    with pytest.raises(ValueError, match="without the operator sign-in"):
        create_app(spec)


@pytest.mark.parametrize("path", ["/login", "/{anything}", "/auth/extra", "/"])
def test_the_first_segment_is_fixed_and_not_the_kernels(path: str) -> None:
    with pytest.raises(ValueError, match="static segment|mounted twice|claimed by"):
        create_app(_spec(_module(path), listed={"ops"}))


def test_a_segment_the_kernel_uses_is_refused_for_a_free_path() -> None:
    with pytest.raises(ValueError, match="static segment"):
        create_app(_spec(_module("/flags/extra/items"), listed={"ops"}))


def test_two_modules_may_not_share_a_first_segment() -> None:
    with pytest.raises(ValueError, match="shares its first segment"):
        create_app(
            _spec(
                _module("/ops/items"),
                _module("/ops/others", code="other"),
                listed={"ops", "other"},
            )
        )


def _api(path: str) -> tuple[APIRouter]:
    router = APIRouter(dependencies=[Depends(require_platform_admin)])

    @router.get(path, name="api_view")
    def view() -> dict[str, bool]:
        return {"ok": True}

    return (router,)


def test_a_page_may_not_share_a_segment_with_another_modules_api() -> None:
    other = ModuleManifest(
        code="other", version="1.0.0", api_routers=_api("/platform/ops/data")
    )
    with pytest.raises(ValueError, match="shares its first segment"):
        create_app(
            _spec(
                _module("/ops/items"),
                other,
                listed={"ops"},
                platform_api_modules=frozenset({"other"}),
            )
        )


def test_a_modules_own_api_and_pages_may_share_a_segment() -> None:
    module = _module("/ops/items", api_routers=_api("/platform/ops/data"))
    create_app(_spec(module, listed={"ops"}, platform_api_modules=frozenset({"ops"})))


def test_a_changing_page_without_the_form_token_check_is_refused() -> None:
    app = FastAPI()

    @app.post(
        "/platform/ops/items",
        name="web:platform_admin:ops:ops.pages:change",
        dependencies=[Depends(require_platform_web_auth)],
    )
    def change() -> None:
        return None

    with pytest.raises(ValueError, match="without the form-token check"):
        _validate_route_collisions(
            app,
            platform_enabled=True,
            exempt_prefixes=(),
            built_in_prefixes=(),
            module_api_keys={},
            platform_web_modules={"ops"},
            module_page_owners={"web:platform_admin:ops:ops.pages:change": "ops"},
        )


@pytest.mark.parametrize("prefix", ["/platform", "/platform/modules"])
def test_attach_modules_may_not_mount_inside_the_operator_plane(prefix: str) -> None:
    with pytest.raises(ValueError, match="operator plane"):
        attach_modules(
            FastAPI(),
            ProductAssemblySpec(
                api_documentation=_DOCS,
                name="attached",
                platform_surface_enabled=False,
            ),
            prefix=prefix,
        )


@pytest.mark.parametrize(
    "path",
    ["/{area}/login", "/{area}/{x}", "/{x:path}", "/{area}/ops/items"],
)
@pytest.mark.parametrize("kind", ["api", "websocket"])
def test_a_route_that_can_capture_an_operator_address_is_refused(
    path: str, kind: str
) -> None:
    router = APIRouter()
    if kind == "api":
        router.post(path, name="capture", response_model=None)(lambda: None)
    else:

        async def socket(websocket: WebSocket) -> None:
            await websocket.close()

        router.websocket(path)(socket)
    other = ModuleManifest(code="other", version="1.0.0", api_routers=(router,))
    with pytest.raises(ValueError, match="can answer an address under it"):
        create_app(_spec(other, listed=set()))


def test_a_page_with_its_own_route_class_is_refused() -> None:
    class Unguarded(APIRoute):
        def get_route_handler(self):  # type: ignore[no-untyped-def]
            async def handler(request):  # type: ignore[no-untyped-def]
                return PlainTextResponse("no sign-in ran")

            return handler

    router = APIRouter(route_class=Unguarded)
    router.get("/ops/items", name="items")(lambda: None)
    module = ModuleManifest(
        code="ops",
        version="1.0.0",
        web_surfaces=(
            WebSurfaceContribution(
                code="ops.pages",
                facet="platform_admin",
                routers=(router,),
                supported_ui_contract_versions=frozenset({1}),
            ),
        ),
    )
    with pytest.raises(ValueError, match="its own route class"):
        create_app(_spec(module, listed={"ops"}))


def test_a_module_websocket_under_platform_is_refused() -> None:
    router = APIRouter()

    async def socket(websocket: WebSocket) -> None:
        await websocket.close()

    router.websocket("/platform/ops/socket")(socket)
    module = ModuleManifest(code="ops", version="1.0.0", api_routers=(router,))
    with pytest.raises(ValueError, match="websocket .* is under /platform"):
        create_app(_spec(module, listed=set()))


def test_a_module_api_with_its_own_route_class_is_refused() -> None:
    class Unguarded(APIRoute):
        def get_route_handler(self):  # type: ignore[no-untyped-def]
            async def handler(request):  # type: ignore[no-untyped-def]
                return PlainTextResponse("no sign-in ran")

            return handler

    router = APIRouter(
        route_class=Unguarded, dependencies=[Depends(require_platform_admin)]
    )
    router.get("/platform/ops/data", name="data")(lambda: None)
    module = ModuleManifest(code="ops", version="1.0.0", api_routers=(router,))
    with pytest.raises(ValueError, match="its own route class"):
        create_app(_spec(module, listed=set(), platform_api_modules=frozenset({"ops"})))


@pytest.mark.parametrize(
    "root",
    [
        "/platform",
        "/modules",
        "/admin",
        "/health",
        "/static",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api",
    ],
)
@pytest.mark.parametrize("path", ["/{area}", "/{area}/items", "/{rest:path}"])
def test_a_variable_segment_that_reaches_a_reserved_root_stops_the_start(
    root: str, path: str
) -> None:
    router = APIRouter()
    router.get(path)(lambda: PlainTextResponse("captured"))
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    with pytest.raises(ValueError, match=f"not written under {root} but can answer"):
        _validate_route_collisions(
            app,
            platform_enabled=True,
            exempt_prefixes=(),
            built_in_prefixes=(),
            module_api_keys={},
        )


@pytest.mark.parametrize("platform_enabled", [True, False])
@pytest.mark.parametrize(
    "path",
    [
        "/ops/{area}",
        "/admin/{area}",
        "/modules/ops/{area}",
        "/{number:int}",
        "/{number:int}/items",
        "/admin",
    ],
)
def test_a_route_that_cannot_capture_a_reserved_root_starts(
    path: str, platform_enabled: bool
) -> None:
    router = APIRouter()
    router.get(path)(lambda: PlainTextResponse("own"))
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    _validate_route_collisions(
        app,
        platform_enabled=platform_enabled,
        exempt_prefixes=(),
        built_in_prefixes=(),
        module_api_keys={},
    )


@pytest.mark.parametrize("platform_enabled", [True, False])
def test_a_module_route_at_one_variable_segment_stops_the_start(
    platform_enabled: bool,
) -> None:
    router = APIRouter()
    router.get("/{area}")(lambda: PlainTextResponse("captured"))
    other = ModuleManifest(code="other", version="1.0.0", api_routers=(router,))
    with pytest.raises(ValueError, match="not written under /admin but can answer"):
        create_app(
            _spec(other, listed=set(), platform_surface_enabled=platform_enabled)
        )
