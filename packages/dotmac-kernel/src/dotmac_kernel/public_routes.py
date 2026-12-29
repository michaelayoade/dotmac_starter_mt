"""Public, read-only routes: open before sign-in, so refused unless declared.

A module declares them (``ModuleManifest.public_routes``); the assembly opts in
PATH BY PATH (``ProductAssemblySpec.public_route_paths``). Nothing here is
inferred: a declared path nobody opted into, or an opted-in path nobody declared,
stops the start.

What a public route is
- GET (and HEAD) only, an exact path with no parameters, no mount.
- No session, no CSRF cookie, no dependency except the database session:
  `get_db` is the only dependency allowed, and a cookie parameter is refused.
- The tenant comes from the host (the tenant resolver); an unknown host is 404.
  Answering on the platform root host with no tenant is a DECLARED exception
  (``PublicRouter.platform_host_paths``), never implied.
- No answer may carry ``Set-Cookie``: it is stripped from every response.
- Limited by its own bounded in-memory counters: first per client address
  (BEFORE the tenant lookup), then per tenant and address. The address is
  ``trusted_client_address``, which believes a forwarded address only from a
  declared proxy. The global limiter sees the proxy's address, so these paths are
  exempt from it (``RateLimitMiddleware(exempt_paths=...)``).
- A production start without declared trusted proxies is refused when any public
  route is on.

The start refuses, each with its own message (see the tests): a path parameter,
a mount or websocket, any method other than GET/HEAD, any dependency other than
`get_db`, a cookie parameter, a reserved root, a path that is not opted in, an
opted-in path nobody declared, a path declared twice, any overlap with another
route (patterns included) and, in production, missing trusted proxies.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.routing import APIRoute
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dotmac_kernel.effective_routes import iter_effective_routes

PUBLIC_METHODS = frozenset({"GET", "HEAD"})
#: Roots a public route may never sit under: other surfaces own them.
RESERVED_ROOTS: tuple[str, ...] = (
    "/static",
    "/platform",
    "/admin",
    "/api",
    "/auth",
    "/login",
    "/health",
    "/docs",
    "/redoc",
    "/openapi",
)


class PublicRouteError(RuntimeError):
    """A public-route declaration the start refuses."""


@dataclass(frozen=True)
class PublicRouter:
    """One router of public routes, as a module declares it."""

    router: APIRouter
    #: Paths that may answer on the platform root host with no tenant. Declared,
    #: never implied; every other public path is 404 without a tenant.
    platform_host_paths: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "platform_host_paths", frozenset(self.platform_host_paths)
        )


@dataclass(frozen=True)
class PublicRoutePlan:
    paths: frozenset[str] = frozenset()
    platform_paths: frozenset[str] = frozenset()
    routers: tuple[APIRouter, ...] = ()
    owners: Mapping[str, str] = field(default_factory=dict)  # path -> module code

    def __bool__(self) -> bool:
        return bool(self.paths)


def _serves_a_frontend(router: Any, _seen: set[int] | None = None) -> bool:
    """Whether a router (or one nested in it) serves a static `frontend()` folder.

    FastAPI 0.140 keeps those as low-priority routes OUTSIDE `router.routes`, so
    the route walk cannot see them: files would be served with no opt-in.
    """
    seen = _seen if _seen is not None else set()
    if id(router) in seen:
        return False
    seen.add(id(router))
    if getattr(router, "_low_priority_routes", None) or getattr(
        router, "_frontend_routes", None
    ):
        return True
    for route in getattr(router, "routes", ()):
        inner = getattr(route, "original_router", None)
        if inner is not None and _serves_a_frontend(inner, seen):
            return True
        effective = getattr(route, "effective_low_priority_routes", None)
        if callable(effective) and effective():
            return True
    return False


def _routes_of(router: APIRouter) -> list[Any]:
    return list(iter_effective_routes(router.routes))


def plan_public_routes(
    manifests: Iterable[Any],
    opted_in: Iterable[str],
    *,
    production: bool,
    trusted_proxies_declared: bool,
    reserved_roots: Sequence[str] = RESERVED_ROOTS,
    switched_off: Iterable[Any] = (),
) -> PublicRoutePlan:
    """Validate the declarations and the opt-in; refuse on the first fault.
    The opt-in of a ``switched_off`` module's path goes with the module."""
    opted = frozenset(opted_in) - {
        route.path
        for manifest in switched_off
        for declared in getattr(manifest, "public_routes", ())
        for route in _routes_of(declared.router)
    }
    paths: dict[str, str] = {}
    platform: set[str] = set()
    routers: list[APIRouter] = []
    for manifest in manifests:
        for declared in getattr(manifest, "public_routes", ()):
            if not isinstance(declared, PublicRouter):
                raise PublicRouteError(
                    f"module {manifest.code!r}: public_routes holds only PublicRouter"
                )
            if _serves_a_frontend(declared.router):
                raise PublicRouteError(
                    f"module {manifest.code!r}: a public router may not serve a "
                    "frontend folder (static files) -- they would bypass the opt-in"
                )
            routers.append(declared.router)
            seen_here: set[str] = set()
            for route in _routes_of(declared.router):
                path = route.path
                where = f"module {manifest.code!r} public route {path!r}"
                if path is None or not isinstance(route.original, APIRoute):
                    raise PublicRouteError(
                        f"{where}: only plain routes are allowed "
                        "(no mount or websocket)"
                    )
                if "{" in path or "}" in path or "*" in path:
                    raise PublicRouteError(f"{where}: path parameters are not allowed")
                methods = frozenset(route.methods or ())
                if not methods or not methods <= PUBLIC_METHODS:
                    raise PublicRouteError(
                        f"{where}: only GET and HEAD are allowed, got {sorted(methods)}"
                    )
                exact = path.startswith("/") and (
                    path == "/" or path == path.rstrip("/")
                )
                if not exact:
                    raise PublicRouteError(f"{where}: not an exact path")
                if any(
                    path == root or path.startswith(root + "/")
                    for root in reserved_roots
                ):
                    raise PublicRouteError(f"{where}: sits under a reserved root")
                if path in paths and path not in seen_here:
                    raise PublicRouteError(
                        f"{where}: also declared by module {paths[path]!r}"
                    )
                seen_here.add(path)
                paths[path] = manifest.code
            platform |= set(declared.platform_host_paths)
    declared_paths = frozenset(paths)
    for path in sorted(declared_paths - opted):
        raise PublicRouteError(
            f"public route {path!r} is declared by module {paths[path]!r} but the "
            "assembly has not opted in to it (ProductAssemblySpec.public_route_paths)"
        )
    for path in sorted(opted - declared_paths):
        raise PublicRouteError(
            f"the assembly opts in to public route {path!r} but no enabled "
            "module declares it"
        )
    for path in sorted(platform - declared_paths):
        raise PublicRouteError(
            f"platform_host_paths names {path!r}, which is not a declared public route"
        )
    if declared_paths and production and not trusted_proxies_declared:
        raise PublicRouteError(
            f"public routes are on in production ({', '.join(sorted(declared_paths))}) "
            "but no trusted proxy is declared: the client address would be the "
            "proxy's, so every visitor would share one limit. Declare the proxies "
            "in ProductAssemblySpec.request_evidence (the reference app reads them "
            "from TRUSTED_PROXY_NETWORKS)."
        )
    return PublicRoutePlan(
        paths=declared_paths,
        platform_paths=frozenset(platform),
        routers=tuple(routers),
        owners=dict(paths),
    )


def mount_public_routes(app: FastAPI, plan: PublicRoutePlan) -> None:
    for router in plan.routers:
        app.include_router(router)


def verify_public_routes(app: FastAPI, plan: PublicRoutePlan) -> None:
    """After EVERY router and mount is in place: refuse any overlap with another
    route (patterns and mounts included) and any session-like dependency."""
    if not plan:
        return
    from dotmac_kernel.deps import get_db

    ours = {
        id(route.endpoint) for router in plan.routers for route in _routes_of(router)
    }
    served = list(iter_effective_routes(app.routes))
    for path in sorted(plan.paths):
        scope = {"type": "http", "path": path, "method": "GET", "root_path": ""}
        mine: list[Any] = []
        for route in served:
            try:
                matched = route.matches(scope)[0]
            except Exception as error:  # fail closed: unknown means overlap
                raise PublicRouteError(
                    f"public route {path!r}: route {route.path!r} cannot be "
                    "checked for overlap"
                ) from error
            if matched == Match.NONE:
                continue
            if isinstance(route.original, APIRoute) and id(route.endpoint) in ours:
                mine.append(route)
            else:
                raise PublicRouteError(
                    f"public route {path!r} overlaps another route "
                    f"({route.path!r}); a pattern or mount may not cover it"
                )
        if len(mine) != 1:
            raise PublicRouteError(
                f"public route {path!r} is served {len(mine)} times, expected once"
            )
        _refuse_session_like(mine[0], path, get_db)


def _refuse_session_like(route: Any, path: str, allowed: Callable[..., Any]) -> None:
    dependant = route.dependant
    if dependant is None:
        return
    if getattr(dependant, "cookie_params", None):
        raise PublicRouteError(f"public route {path!r} reads a cookie")

    def walk(node: Any) -> None:
        if getattr(node, "cookie_params", None):
            raise PublicRouteError(f"public route {path!r} reads a cookie")
        if getattr(node, "security_requirements", None):
            raise PublicRouteError(f"public route {path!r} requires authentication")
        for dependency in getattr(node, "dependencies", ()):
            if dependency.call is not allowed:
                name = getattr(dependency.call, "__name__", repr(dependency.call))
                raise PublicRouteError(
                    f"public route {path!r} depends on {name!r}; only get_db is "
                    "allowed (no session, CSRF or permission dependency)"
                )
            walk(dependency)

    walk(dependant)


class _Limiter:
    """Bounded in-memory counters of its own; never the sign-in store."""

    def __init__(self, *, window_seconds: int, max_keys: int) -> None:
        from dotmac_kernel.middleware.rate_limit import MemoryStore

        self._store = MemoryStore(max_keys=max_keys)
        self._window = window_seconds

    def hit(self, key: str, limit: int) -> int:
        """0 when allowed, else the seconds to wait."""
        _, retry_after = self._store.hit(
            key, time.monotonic(), window_seconds=self._window, limit=limit
        )
        return int(retry_after or 0)


def _limited(retry_after: int) -> Response:
    return JSONResponse(
        {"error": {"code": "rate_limited", "message": "Rate limit exceeded"}},
        status_code=429,
        headers={"Retry-After": str(retry_after)},
    )


Response = JSONResponse | PlainTextResponse


class PublicRoutesAddressMiddleware:
    """OUTER stage, before the tenant lookup: method, per-address limit, and the
    removal of `Set-Cookie` from every answer on a public path."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        paths: frozenset[str],
        limiter: _Limiter,
        per_address: int,
    ) -> None:
        self.app = app
        self.paths = paths
        self.limiter = limiter
        self.per_address = per_address

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        if scope["method"] not in PUBLIC_METHODS:
            response = PlainTextResponse(
                "Method Not Allowed", status_code=405, headers={"Allow": "GET, HEAD"}
            )
            await response(scope, receive, send)
            return
        from dotmac_kernel.middleware.rate_limit import trusted_client_address

        address = trusted_client_address(Request(scope))
        retry_after = self.limiter.hit(f"address:{address}", self.per_address)
        if retry_after:
            await _limited(retry_after)(scope, receive, send)
            return

        async def without_cookies(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"set-cookie"
                ]
            await send(message)

        await self.app(scope, receive, without_cookies)


class PublicRoutesTenantMiddleware:
    """INNER stage, after the tenant lookup: no tenant is 404 (except the declared
    platform-host exception), then the per-tenant-and-address limit."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        paths: frozenset[str],
        platform_paths: frozenset[str],
        platform_root: str,
        limiter: _Limiter,
        per_tenant_address: int,
    ) -> None:
        self.app = app
        self.paths = paths
        self.platform_paths = platform_paths
        self.platform_root = platform_root.lower().lstrip(".")
        self.limiter = limiter
        self.per_tenant_address = per_tenant_address

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        tenant = getattr(request.state, "tenant", None)
        if tenant is None:
            host = (request.headers.get("host") or "").split(":")[0].lower()
            declared = (
                scope["path"] in self.platform_paths
                and bool(self.platform_root)
                and host == self.platform_root
            )
            if not declared:
                await PlainTextResponse("Not Found", status_code=404)(
                    scope, receive, send
                )
                return
            key = "platform"
        else:
            key = str(tenant.id)
        from dotmac_kernel.middleware.rate_limit import trusted_client_address

        address = trusted_client_address(request)
        retry_after = self.limiter.hit(
            f"tenant:{key}:{address}", self.per_tenant_address
        )
        if retry_after:
            await _limited(retry_after)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def new_limiter(*, window_seconds: int, max_keys: int) -> _Limiter:
    return _Limiter(window_seconds=window_seconds, max_keys=max_keys)


__all__ = [
    "PUBLIC_METHODS",
    "RESERVED_ROOTS",
    "PublicRouteError",
    "PublicRoutePlan",
    "PublicRouter",
    "PublicRoutesAddressMiddleware",
    "PublicRoutesTenantMiddleware",
    "mount_public_routes",
    "new_limiter",
    "plan_public_routes",
    "verify_public_routes",
]
