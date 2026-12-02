"""Route checks walk the EFFECTIVE route set (routers added by include_router).

FastAPI 0.140 stores ``include_router`` as one lazy ``_IncludedRouter`` entry
that is not an ``APIRoute``; through 0.115 the routes are copied into
``app.routes``. Every test runs in two modes so the included-router case is
proved on whichever FastAPI the job installs:

* ``real``  - ``include_router`` of the installed FastAPI (lazy on 0.140);
* ``lazy``  - a stand-in that exposes ``effective_route_contexts()`` exactly as
  0.140's wrapper does, so the 0.115 CI lane still exercises that shape.

The same file runs against FastAPI 0.140.13 in the ``console-document-policy``
job.
"""

from __future__ import annotations

from types import SimpleNamespace

import fastapi
import pytest
from dotmac_kernel.api_documentation import documentation_routes
from dotmac_kernel.app_factory import _module_api_keys, _validate_route_collisions
from dotmac_kernel.effective_routes import (
    includes_unflattened_router,
    iter_effective_routes,
)
from dotmac_kernel.middleware.rate_limit import (
    _matched_template,
    declared_route_templates,
)
from dotmac_kernel.platform_auth import require_platform_admin
from dotmac_kernel.testing.route_inventory import route_inventory
from dotmac_kernel.web_surfaces import RouteCompositionError, surface_router_routes
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Match

MODES = ["real", "lazy"]
FASTAPI_LAZY = tuple(int(p) for p in fastapi.__version__.split(".")[:2]) >= (0, 140)
WEB = "web:learner:mod:surf:"


class _Lazy:
    """Shape of FastAPI 0.140's ``_IncludedRouter`` (not an ``APIRoute``)."""

    def __init__(self, router: APIRouter, prefix: str) -> None:
        self.router = router
        self.prefix = prefix
        self.include_context = SimpleNamespace(prefix=prefix)

    def effective_route_contexts(self):
        for route in self.router.routes:
            path = self.prefix + route.path
            if isinstance(route, APIRoute):
                yield SimpleNamespace(
                    original_route=route,
                    starlette_route=None,
                    path=path,
                    name=route.name,
                    methods=route.methods,
                    dependant=route.dependant,
                    matches=lambda scope, p=path: (
                        (Match.FULL, {}) if scope["path"] == p else (Match.NONE, {})
                    ),
                )
            else:
                yield SimpleNamespace(
                    original_route=route,
                    starlette_route=SimpleNamespace(
                        path=path, name=route.name, methods=route.methods
                    ),
                )


def _app() -> FastAPI:
    return FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def mount(router: APIRouter, mode: str, prefix: str = "") -> tuple[FastAPI, object]:
    """An app with ``router`` included, plus a router-like holder of it."""
    app = _app()
    if mode == "real":
        holder = APIRouter()
        holder.include_router(router, prefix=prefix)
        app.include_router(holder)
        if FASTAPI_LAZY:
            # Self-proof: on 0.140 "real" mode really is the lazy shape.
            assert includes_unflattened_router(holder.routes)
            assert includes_unflattened_router(app.routes)
        return app, holder
    lazy = _Lazy(router, prefix)
    app.router.routes.append(lazy)
    return app, SimpleNamespace(routes=[lazy])


def _router(*routes: tuple[str, str], guarded: bool = False) -> APIRouter:
    guards = [Depends(require_platform_admin)] if guarded else []
    router = APIRouter(dependencies=guards)
    for path, name in routes:
        router.add_api_route(path, lambda: None, methods=["GET"], name=name)
    return router


def _collisions(app: FastAPI, holder: object | None = None, **kwargs) -> None:
    keys = (
        _module_api_keys([SimpleNamespace(code="ops", api_routers=[holder])])
        if holder is not None
        else {}
    )
    _validate_route_collisions(
        app,
        platform_enabled=kwargs.pop("platform_enabled", False),
        exempt_prefixes=(),
        built_in_prefixes=(),
        module_api_keys=keys,
        **kwargs,
    )


# --- the walker -------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_walker_yields_prefixed_routes_of_included_routers(mode: str) -> None:
    app, _ = mount(_router(("/x", "x")), mode, prefix="/v1")
    walked = iter_effective_routes(app.routes)
    served = [(r.path, r.name, r.original.__class__) for r in walked]
    assert served == [("/v1/x", "x", APIRoute)]


def test_lazy_entry_is_detected_and_plain_routes_pass_through() -> None:
    assert includes_unflattened_router([_Lazy(_router(("/x", "x")), "")])
    router = _router(("/x", "x"))
    assert not includes_unflattened_router(router.routes)
    assert [r.path for r in iter_effective_routes(router.routes)] == ["/x"]


# --- duplicate routes -------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_duplicate_of_a_direct_route_inside_an_included_router_is_refused(
    mode: str,
) -> None:
    app, _ = mount(_router(("/health", "health_again")), mode)
    app.add_api_route("/health", lambda: None, methods=["GET"], name="health")
    with pytest.raises(ValueError, match="mounted twice"):
        _collisions(app)


@pytest.mark.parametrize("mode", MODES)
def test_duplicate_inside_one_included_router_is_refused(mode: str) -> None:
    app, _ = mount(_router(("/a", "one"), ("/a", "two")), mode, prefix="/v1")
    with pytest.raises(ValueError, match="mounted twice"):
        _collisions(app)


@pytest.mark.parametrize("mode", MODES)
def test_prefix_makes_the_effective_path_the_collision_key(mode: str) -> None:
    app, _ = mount(_router(("/health", "inner")), mode, prefix="/v1")
    app.add_api_route("/health", lambda: None, methods=["GET"], name="health")
    _collisions(app)  # /v1/health and /health are different routes
    app.add_api_route("/v1/health", lambda: None, methods=["GET"], name="clash")
    with pytest.raises(ValueError, match="mounted twice"):
        _collisions(app)


# --- inventory --------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_route_inventory_includes_included_router_routes(mode: str) -> None:
    app, _ = mount(_router(("/x", "x"), ("/y", "y")), mode, prefix="/v1")
    app.add_api_route("/health", lambda: None, methods=["GET"], name="health")
    assert route_inventory(app) == [
        ("GET", "/health", "health"),
        ("GET", "/v1/x", "x"),
        ("GET", "/v1/y", "y"),
    ]


# --- the #1171 surface refusals, with the offender inside an included router -


@pytest.mark.parametrize("mode", MODES)
def test_web_route_under_a_reserved_root_is_refused(mode: str) -> None:
    app, _ = mount(_router(("/x", f"{WEB}x")), mode, prefix="/api")
    with pytest.raises(ValueError, match="reserved root"):
        _collisions(app)


@pytest.mark.parametrize("mode", MODES)
def test_web_route_under_platform_is_refused_when_platform_enabled(mode: str) -> None:
    app, _ = mount(_router(("/{x}", f"{WEB}x")), mode, prefix="/platform")
    with pytest.raises(ValueError, match="reserved root"):
        _collisions(app, platform_enabled=True)


@pytest.mark.parametrize("mode", MODES)
def test_module_api_under_a_kernel_owned_root_is_refused(mode: str) -> None:
    app, holder = mount(_router(("/steal", "steal")), mode, prefix="/static")
    with pytest.raises(ValueError, match="kernel-owned root"):
        _collisions(app, holder)


@pytest.mark.parametrize("mode", MODES)
def test_module_api_route_named_like_a_surface_is_refused(mode: str) -> None:
    app, holder = mount(_router(("/ok", f"{WEB}x")), mode, prefix="/v1")
    with pytest.raises(ValueError, match="named like a browser surface"):
        _collisions(app, holder)


@pytest.mark.parametrize("mode", MODES)
def test_unlisted_module_under_platform_is_refused(mode: str) -> None:
    app, holder = mount(
        _router(("/ops/items", "items"), guarded=True), mode, prefix="/platform"
    )
    with pytest.raises(ValueError, match="platform_api_modules"):
        _collisions(app, holder, platform_enabled=True)


@pytest.mark.parametrize("mode", MODES)
def test_listed_module_under_platform_needs_the_admin_guard(mode: str) -> None:
    app, holder = mount(_router(("/ops/items", "items")), mode, prefix="/platform")
    with pytest.raises(ValueError, match="without require_platform_admin"):
        _collisions(
            app, holder, platform_enabled=True, platform_api_modules=frozenset({"ops"})
        )


@pytest.mark.parametrize("mode", MODES)
def test_listed_guarded_module_under_platform_is_accepted(mode: str) -> None:
    app, holder = mount(
        _router(("/ops/items", "items"), guarded=True), mode, prefix="/platform"
    )
    _collisions(
        app, holder, platform_enabled=True, platform_api_modules=frozenset({"ops"})
    )


@pytest.mark.parametrize("mode", MODES)
def test_module_cannot_take_a_kernel_platform_segment(mode: str) -> None:
    kernel = _router(("/auth/login", "login"))
    app, holder = mount(
        _router(("/auth/extra", "extra"), guarded=True), mode, prefix="/platform"
    )
    app.include_router(kernel, prefix="/platform")
    with pytest.raises(ValueError, match="static segment"):
        _collisions(
            app, holder, platform_enabled=True, platform_api_modules=frozenset({"ops"})
        )


@pytest.mark.parametrize("mode", MODES)
def test_plain_starlette_route_in_an_included_module_router_is_refused(
    mode: str,
) -> None:
    router = APIRouter()
    router.add_route("/x", lambda request: None, methods=["GET"])
    _, holder = mount(router, mode, prefix="/platform")
    with pytest.raises(ValueError, match="only FastAPI APIRoutes"):
        _module_api_keys([SimpleNamespace(code="sneaky", api_routers=[holder])])


def test_surface_router_with_a_lazy_included_router_is_refused() -> None:
    holder = SimpleNamespace(routes=[_Lazy(_router(("/x", "x")), "/sub")])
    with pytest.raises(RouteCompositionError) as refused:
        surface_router_routes(holder, owner="ops", code="pages")  # type: ignore[arg-type]
    assert "ops:pages" in str(refused.value)
    assert "'/sub'" in str(refused.value)
    flat = _router(("/x", "x"))
    assert surface_router_routes(flat, owner="ops", code="pages") == list(flat.routes)


def test_surface_router_using_the_real_include_router() -> None:
    """Real FastAPI objects: refused where lazy (0.140), flat where not (0.115)."""
    outer = APIRouter()
    outer.include_router(_router(("/x", "x")), prefix="/sub")
    if FASTAPI_LAZY:
        with pytest.raises(RouteCompositionError, match=r"ops:pages.*'/sub'"):
            surface_router_routes(outer, owner="ops", code="pages")
    else:
        routes = surface_router_routes(outer, owner="ops", code="pages")
        assert [route.path for route in routes] == ["/sub/x"]


def test_included_routes_are_lazy_exactly_on_fastapi_0140() -> None:
    outer = APIRouter()
    outer.include_router(_router(("/x", "x")))
    assert includes_unflattened_router(outer.routes) is FASTAPI_LAZY
    if FASTAPI_LAZY:
        assert not any(isinstance(route, APIRoute) for route in outer.routes)


def test_module_api_router_with_a_nested_include_is_accepted() -> None:
    """Stated loosening on 0.140: a nested include is no longer refused outright;
    its effective routes are keyed (and so checked, see the kernel-owned-root
    test above) like any other."""
    nested = APIRouter()
    nested.include_router(_router(("/steal", "steal")), prefix="/static")
    keys = _module_api_keys([SimpleNamespace(code="ops", api_routers=[nested])])
    assert ("GET", "/static/steal") in keys


# --- other walkers of the served route table --------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_rate_limit_templates_see_included_routes(mode: str) -> None:
    app, _ = mount(_router(("/login", "login")), mode, prefix="/api/v1")
    assert ("/api/v1/login", frozenset({"GET"})) in set(
        declared_route_templates(app.routes)
    )
    scope = {"type": "http", "method": "GET", "path": "/api/v1/login", "root_path": ""}
    assert _matched_template(app.routes, scope) == "/api/v1/login"


@pytest.mark.parametrize("mode", MODES)
def test_documentation_routes_see_included_routes(mode: str) -> None:
    app, _ = mount(_router(("/docs", "shadow_docs")), mode)
    assert [route.path for route in documentation_routes(app)] == ["/docs"]
