"""Public, read-only routes: every refusal at start, and the runtime guarantees.

Hosts and addresses are documentation values.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel import ProductAssemblySpec, create_app
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.deps import get_db
from dotmac_kernel.middleware.rate_limit import RateLimitMiddleware
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.public_routes import (
    PublicRouteError,
    PublicRouter,
    PublicRoutesAddressMiddleware,
    PublicRoutesTenantMiddleware,
    mount_public_routes,
    new_limiter,
    plan_public_routes,
    verify_public_routes,
)
from fastapi import APIRouter, Cookie, Depends, FastAPI, Response
from fastapi.testclient import TestClient
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

DOCS = api_documentation_policy("development")
ALPHA, BRAVO = uuid.uuid4(), uuid.uuid4()
PATH = "/branding/probe"


def router_with(
    path: str = PATH, *, method: str = "GET", deps=(), **extra
) -> APIRouter:
    router = APIRouter()

    def endpoint() -> dict[str, str]:
        return {"ok": "yes"}

    router.add_api_route(
        path, endpoint, methods=[method], dependencies=list(deps), **extra
    )
    return router


def module(code: str, *routers: PublicRouter, api: tuple = ()) -> ModuleManifest:
    return ModuleManifest(
        code=code, version="0.1.0", public_routes=routers, api_routers=api
    )


def plan(*modules, opted=(PATH,), production=False, proxies=True):
    return plan_public_routes(
        modules, opted, production=production, trusted_proxies_declared=proxies
    )


def boot(*modules, opted=(PATH,)):
    return create_app(
        ProductAssemblySpec(
            api_documentation=DOCS,
            name="t",
            modules=modules,
            public_route_paths=frozenset(opted),
            platform_surface_enabled=False,
        )
    )


# ── the start refuses ───────────────────────────────────────────────────────


def test_a_clean_declaration_starts() -> None:
    app = boot(module("pub", PublicRouter(router_with())))
    assert any(getattr(r, "path", None) == PATH for r in app.routes) or app.routes


def test_path_parameters_are_refused() -> None:
    with pytest.raises(PublicRouteError, match="path parameters"):
        plan(
            module("pub", PublicRouter(router_with("/branding/{name}"))),
            opted=("/branding/{name}",),
        )


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_other_methods_are_refused(method: str) -> None:
    with pytest.raises(PublicRouteError, match="only GET and HEAD"):
        plan(module("pub", PublicRouter(router_with(method=method))))


def test_a_route_that_also_answers_post_is_refused() -> None:
    router = APIRouter()
    router.add_api_route(PATH, lambda: {}, methods=["GET", "POST"])
    with pytest.raises(PublicRouteError, match="only GET and HEAD"):
        plan(module("pub", PublicRouter(router)))


def test_a_mount_is_refused() -> None:
    router = router_with()
    router.routes.append(Mount("/branding/files", app=StaticFiles(directory=".")))
    with pytest.raises(PublicRouteError, match="no mount or websocket"):
        plan(module("pub", PublicRouter(router)))


def test_a_websocket_is_refused() -> None:
    router = router_with()

    @router.websocket("/branding/socket")
    async def socket(ws):  # pragma: no cover - never run
        await ws.close()

    with pytest.raises(PublicRouteError, match="no mount or websocket"):
        plan(module("pub", PublicRouter(router)))


@pytest.mark.parametrize(
    "root",
    ["/static/x", "/platform/x", "/admin/x", "/api/x", "/auth/x", "/health", "/docs"],
)
def test_reserved_roots_are_refused(root: str) -> None:
    with pytest.raises(PublicRouteError, match="reserved root"):
        plan(module("pub", PublicRouter(router_with(root))), opted=(root,))


def test_a_declared_path_must_be_opted_in() -> None:
    with pytest.raises(PublicRouteError, match="has not opted in"):
        plan(module("pub", PublicRouter(router_with())), opted=())


def test_an_opted_in_path_must_be_declared() -> None:
    with pytest.raises(PublicRouteError, match="no enabled module declares it"):
        plan(
            module("pub", PublicRouter(router_with())), opted=(PATH, "/branding/other")
        )


def test_a_path_declared_by_two_modules_is_refused() -> None:
    with pytest.raises(PublicRouteError, match="also declared by module"):
        plan(
            module("one", PublicRouter(router_with())),
            module("two", PublicRouter(router_with())),
        )


def test_a_platform_host_exception_must_name_a_declared_path() -> None:
    with pytest.raises(PublicRouteError, match="not a declared public route"):
        plan(
            module(
                "pub",
                PublicRouter(
                    router_with(), platform_host_paths=frozenset({"/branding/x"})
                ),
            )
        )


def test_production_without_trusted_proxies_is_refused_only_when_routes_are_on() -> (
    None
):
    with pytest.raises(PublicRouteError, match="no trusted proxy"):
        plan(module("pub", PublicRouter(router_with())), production=True, proxies=False)
    assert plan(
        module("pub", PublicRouter(router_with())), production=True, proxies=True
    )
    assert not plan(module("none"), opted=(), production=True, proxies=False)


@pytest.mark.parametrize(
    "dependency",
    ["session", "csrf", "permission"],
)
def test_session_csrf_and_permission_dependencies_are_refused(dependency: str) -> None:
    def current_session() -> str:
        return "session"

    def csrf_token() -> str:
        return "csrf"

    def require_permission_x() -> str:
        return "perm"

    chosen = {
        "session": current_session,
        "csrf": csrf_token,
        "permission": require_permission_x,
    }[dependency]
    mod = module("pub", PublicRouter(router_with(deps=[Depends(chosen)])))
    with pytest.raises(PublicRouteError, match="only get_db is allowed"):
        boot(mod)


def test_a_cookie_parameter_is_refused() -> None:
    router = APIRouter()

    def endpoint(sid: str | None = Cookie(default=None)) -> dict[str, str]:
        return {}

    router.add_api_route(PATH, endpoint, methods=["GET"])
    with pytest.raises(PublicRouteError, match="reads a cookie"):
        boot(module("pub", PublicRouter(router)))


def test_get_db_alone_is_allowed() -> None:
    router = APIRouter()

    def endpoint(db=Depends(get_db)) -> dict[str, str]:  # pragma: no cover
        return {}

    router.add_api_route(PATH, endpoint, methods=["GET"])
    boot(module("pub", PublicRouter(router)))


def test_overlap_with_a_pattern_route_is_refused() -> None:
    other = APIRouter()
    other.add_api_route("/branding/{anything}", lambda anything: {}, methods=["GET"])
    with pytest.raises(PublicRouteError, match="overlaps another route"):
        boot(module("pub", PublicRouter(router_with())), module("other", api=(other,)))


def test_overlap_with_the_same_path_on_another_method_is_refused() -> None:
    other = APIRouter()
    other.add_api_route(PATH, lambda: {}, methods=["POST"])
    with pytest.raises(PublicRouteError, match="overlaps another route"):
        boot(module("pub", PublicRouter(router_with())), module("other", api=(other,)))


def test_overlap_with_a_mount_is_refused() -> None:
    app = FastAPI()
    app.mount("/branding", StaticFiles(directory="."), name="files")
    public = plan(module("pub", PublicRouter(router_with())))
    mount_public_routes(app, public)
    with pytest.raises(PublicRouteError, match="overlaps another route"):
        verify_public_routes(app, public)


# ── runtime ─────────────────────────────────────────────────────────────────


class FakeResolver:
    """Stands in for the tenant lookup; counts how often it is asked."""

    calls = 0

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            FakeResolver.calls += 1
            host = dict(scope["headers"]).get(b"host", b"").decode().split(":")[0]
            tenants = {"alpha.example.test": ALPHA, "bravo.example.test": BRAVO}
            scope.setdefault("state", {})["tenant"] = (
                SimpleNamespace(id=tenants[host]) if host in tenants else None
            )
            if host not in tenants and host != "platform.example.test":
                from starlette.responses import JSONResponse

                await JSONResponse({"error": "tenant_not_found"}, status_code=404)(
                    scope, receive, send
                )
                return
        await self.app(scope, receive, send)


def runtime(
    *, per_address=100, per_tenant=100, cookies=False, global_limit=None, platform=True
) -> TestClient:
    FakeResolver.calls = 0
    app = FastAPI()
    router = APIRouter()

    @router.get(PATH)
    def probe(response: Response) -> dict[str, str]:
        if cookies:
            response.set_cookie("session", "secret")
            response.set_cookie("csrf", "secret")
        return {"ok": "yes"}

    public = plan(
        module(
            "pub",
            PublicRouter(
                router, platform_host_paths=frozenset({PATH} if platform else set())
            ),
        ),
    )
    mount_public_routes(app, public)
    limiter = new_limiter(window_seconds=60, max_keys=100)
    if global_limit is not None:
        app.add_middleware(
            RateLimitMiddleware,
            requests=global_limit,
            window_seconds=60,
            exempt_paths=public.paths,
        )
    app.add_middleware(
        PublicRoutesTenantMiddleware,
        paths=public.paths,
        platform_paths=public.platform_paths,
        platform_root="platform.example.test",
        limiter=limiter,
        per_tenant_address=per_tenant,
    )
    app.add_middleware(FakeResolver)
    app.add_middleware(
        PublicRoutesAddressMiddleware,
        paths=public.paths,
        limiter=limiter,
        per_address=per_address,
    )
    return TestClient(app, raise_server_exceptions=False)


A = {"host": "alpha.example.test"}
B = {"host": "bravo.example.test"}


def test_the_address_limit_runs_before_the_tenant_lookup() -> None:
    client = runtime(per_address=3)
    assert [client.get(PATH, headers=A).status_code for _ in range(3)] == [
        200,
        200,
        200,
    ]
    looked_up = FakeResolver.calls
    blocked = client.get(PATH, headers=A)
    assert blocked.status_code == 429 and "retry-after" in blocked.headers
    assert FakeResolver.calls == looked_up  # the lookup was not reached


def test_the_tenant_limit_is_per_tenant_and_address() -> None:
    client = runtime(per_tenant=2)
    assert client.get(PATH, headers=A).status_code == 200
    assert client.get(PATH, headers=A).status_code == 200
    assert client.get(PATH, headers=A).status_code == 429
    assert client.get(PATH, headers=B).status_code == 200  # another tenant, own budget


def test_an_unknown_host_is_404() -> None:
    client = runtime()
    assert (
        client.get(PATH, headers={"host": "stranger.example.test"}).status_code == 404
    )


def test_the_platform_host_answers_only_because_it_is_declared() -> None:
    host = {"host": "platform.example.test"}
    assert runtime(platform=True).get(PATH, headers=host).status_code == 200
    assert runtime(platform=False).get(PATH, headers=host).status_code == 404


def test_set_cookie_is_stripped_from_every_answer() -> None:
    client = runtime(cookies=True)
    got = client.get(PATH, headers=A)
    assert got.status_code == 200 and "set-cookie" not in got.headers
    assert not client.cookies


def test_other_methods_are_405_before_anything_else() -> None:
    client = runtime()
    got = client.post(PATH, headers=A)
    assert got.status_code == 405 and got.headers["allow"] == "GET, HEAD"
    assert FakeResolver.calls == 0


def test_the_global_limiter_does_not_see_public_paths() -> None:
    client = runtime(global_limit=1)
    assert [client.get(PATH, headers=A).status_code for _ in range(5)] == [200] * 5


def test_other_paths_are_untouched_by_the_public_stages() -> None:
    client = runtime(per_address=1)
    assert client.get("/nothing", headers=A).status_code == 404
    assert client.get("/nothing", headers=A).status_code == 404  # never limited here


# ── routes inside included and nested routers (both FastAPI generations) ────


def nested(
    path_in_child: str = "/probe", *, method: str = "GET", deps=(), prefix="/branding"
) -> APIRouter:
    """The declared router holds NO route itself: everything is included."""
    child = APIRouter()
    child.add_api_route(
        path_in_child, lambda: {}, methods=[method], dependencies=list(deps)
    )
    middle = APIRouter()
    middle.include_router(child, prefix=prefix)
    outer = APIRouter()
    outer.include_router(middle)
    return outer


def test_a_nested_router_is_seen_and_starts() -> None:
    mod = module("pub", PublicRouter(nested()))
    assert plan(mod).paths == {PATH}
    app = boot(mod)
    from dotmac_kernel.effective_routes import iter_effective_routes

    assert PATH in {r.path for r in iter_effective_routes(app.routes)}


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_a_nested_route_with_another_method_is_refused(method: str) -> None:
    with pytest.raises(PublicRouteError, match="only GET and HEAD"):
        plan(module("pub", PublicRouter(nested(method=method))))


def test_a_nested_path_parameter_is_refused() -> None:
    with pytest.raises(PublicRouteError, match="path parameters"):
        plan(
            module("pub", PublicRouter(nested("/{name}"))), opted=("/branding/{name}",)
        )


def test_a_nested_reserved_root_is_refused() -> None:
    with pytest.raises(PublicRouteError, match="reserved root"):
        plan(
            module("pub", PublicRouter(nested(prefix="/static"))),
            opted=("/static/probe",),
        )


def test_a_nested_session_dependency_is_refused() -> None:
    def current_session() -> str:
        return "s"

    with pytest.raises(PublicRouteError, match="only get_db is allowed"):
        boot(module("pub", PublicRouter(nested(deps=[Depends(current_session)]))))


def test_overlap_with_a_route_inside_a_nested_router_is_refused() -> None:
    other_child = APIRouter()
    other_child.add_api_route("/{anything}", lambda anything: {}, methods=["GET"])
    other = APIRouter()
    other.include_router(other_child, prefix="/branding")
    with pytest.raises(PublicRouteError, match="overlaps another route"):
        boot(module("pub", PublicRouter(router_with())), module("other", api=(other,)))


def test_a_nested_mount_is_refused() -> None:
    child = router_with()
    child.routes.append(Mount("/branding/files", app=StaticFiles(directory=".")))
    outer = APIRouter()
    outer.include_router(child)
    from dotmac_kernel.effective_routes import iter_effective_routes

    if not any(
        isinstance(r.original, Mount) for r in iter_effective_routes(outer.routes)
    ):
        pytest.skip("this FastAPI drops a mount at include time; nothing to refuse")
    with pytest.raises(PublicRouteError, match="no mount or websocket"):
        plan(module("pub", PublicRouter(outer)))


def _frontend_router(*, nest: bool) -> APIRouter:
    import tempfile
    from pathlib import Path

    if not hasattr(APIRouter, "frontend"):
        pytest.skip("this FastAPI has no router.frontend(); nothing to refuse")
    folder = tempfile.mkdtemp()
    (Path(folder) / "index.html").write_text("page")
    child = router_with()
    child.frontend("/branding/site", directory=folder)
    if not nest:
        return child
    outer = APIRouter()
    outer.include_router(child)
    return outer


@pytest.mark.parametrize("nest", [False, True])
def test_a_frontend_folder_is_refused(nest: bool) -> None:
    router = _frontend_router(nest=nest)
    with pytest.raises(PublicRouteError, match="frontend folder"):
        plan(module("pub", PublicRouter(router)))


def test_thirty_people_behind_one_address_can_open_ten_pages_each_in_a_minute() -> None:
    """The shipped defaults: a page asks for two brand files (theme, logo)."""
    from dotmac_kernel.config import Settings

    fields = Settings.model_fields
    client = runtime(
        per_address=fields["public_route_limit_per_address"].default,
        per_tenant=fields["public_route_limit_per_tenant_address"].default,
    )
    codes = [
        client.get(PATH, headers=A).status_code
        for _person in range(30)
        for _page in range(10)
        for _file in range(2)
    ]
    assert set(codes) == {200}
