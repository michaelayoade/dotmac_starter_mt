"""Pages open without signing in that take a form or have a parameter.

``public_routes`` stays for exact, read-only paths. Everything else a module
opens is declared here (``ModuleManifest.open_pages``), and the start refuses a
module's open route that is in neither. What is declared is applied by the
kernel: the counters shared by all processes, the size of what comes in and no
caching where a person's data is shown.

The pages of a module's web surface are open when the app names them as a
facet's entry routes or the facet has no sign-in; they are judged the same way.
A sign-in page isn't declared here: its form is marked ``counts_sign_in`` and
asks the sign-in limiter itself. Websockets and route classes of a module's own
are refused: neither can be seen to run a guard.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, compile_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The declarations are read by every manifest, so what applies them is imported
# where it is used.

logger = logging.getLogger(__name__)

#: What keeps somebody else from sending in a person's name:
#: ``csrf`` the form token; ``credentials`` a password in a JSON body;
#: ``address_key`` an unguessable key in the address, for machines;
#: ``signed`` a signature or one-time code over the body, checked by the route;
#: ``visitor_key`` no cookie is read: a visitor's key travels in a header, which
#: a browser sends for another website only after asking, and the route answers
#: that question for the organisation's own listed websites alone. The start
#: refuses such a page unless a dependency of its route is marked with
#: `checks_visitor_key`, and the kernel takes cookies and ``Authorization`` off
#: the request, so nobody acts there as a signed-in person.
FORMS: Final = frozenset(
    {"csrf", "credentials", "address_key", "signed", "visitor_key"}
)


#: What a page does when the shared counter can't count: ``refuse`` answers
#: "try again shortly" and is the rule; ``allow`` goes on, counted in each
#: process at half the limit, only where an outage must not stop somebody
#: (unsubscribing, reading the terms, a provider's message), never where a code,
#: a form's content or a mail goes; ``sign_in`` leaves it to the sign-in's own
#: count per account, which refuses.
UNCOUNTED: Final = frozenset({"refuse", "allow", "sign_in"})


_CHECKS_KEY: Final = "__dotmac_checks_visitor_key__"
_CREDENTIALS: Final = frozenset({b"cookie", b"authorization"})


def checks_visitor_key[Check](dependency: Check) -> Check:
    """Marks the dependency that lets a ``visitor_key`` call in: it refuses one
    from a website that is not listed."""
    setattr(dependency, _CHECKS_KEY, True)
    return dependency


class OpenPageError(RuntimeError):
    """An open page the start refuses."""


@dataclass(frozen=True, slots=True)
class OpenPage:
    method: str
    #: The path as served, parameters in braces.
    path: str
    why: str
    #: ``(tries, seconds)`` from one address.
    per_address: tuple[int, int]
    #: ``(tries, seconds)`` from one browser, told by its form cookie.
    per_visitor: tuple[int, int] | None = None
    #: The most that may be sent. Required where something is sent.
    max_bytes: int = 0
    form: str = ""
    #: A person's data is shown or sent: the answer is never cached.
    personal: bool = True
    uncounted: str = "refuse"
    #: The route answers a refusal itself, for a page that has to look like none
    #: while it is shut. The kernel only counts and says so (`refused`); the
    #: route must answer it before doing or reading anything, and bounds what it
    #: reads itself.
    route_answers: bool = False

    def __post_init__(self) -> None:
        where = f"open page {self.method} {self.path}"
        if self.method not in ("GET", "POST"):
            raise OpenPageError(f"{where}: GET or POST")
        if not self.path.startswith("/") or not self.why.strip():
            raise OpenPageError(f"{where}: say the path and why it is open")
        for limit in (self.per_address, self.per_visitor):
            if limit is not None and (limit[0] < 1 or limit[1] < 1):
                raise OpenPageError(f"{where}: a limit is (tries, seconds)")
        if self.uncounted not in UNCOUNTED:
            raise OpenPageError(f"{where}: uncounted is one of {sorted(UNCOUNTED)}")
        if self.method == "POST" and (self.form not in FORMS or self.max_bytes < 1):
            raise OpenPageError(f"{where}: say how the form is protected and max_bytes")


Table = list[tuple[str, Any, OpenPage]]

_COUNTS_SIGN_IN: Final = "_dotmac_counts_sign_in"


def counts_sign_in[F: Callable[..., Any]](endpoint: F) -> F:
    """For a sign-in form's handler that asks the sign-in limiter, per account,
    before it looks at what was typed. Put it under the route decorator."""
    setattr(endpoint, _COUNTS_SIGN_IN, True)
    return endpoint


def _web_routes(registry: Any) -> tuple[dict[Any, str], set[Any], set[Any]]:
    """Of the modules' web surfaces: who owns each handler, which are open and
    which of the open ones are a sign-in's own."""
    from dotmac_kernel.web_surfaces import WebRouteRef

    owners: dict[Any, str] = {}
    open_to_all: set[Any] = set()
    sign_in: set[Any] = set()
    for surface in () if registry is None else registry.surfaces:
        if surface.built_in:
            continue
        facet = registry.facet(surface.contribution.facet)
        code = facet.authentication_profile
        profile = registry.authentication_profile(code) if code else None
        signs_in = profile is not None and profile.provider is not None
        routes = [
            route
            for router in surface.contribution.routers
            for route in router.routes
            if isinstance(route, APIRoute)
        ]
        counted = {r.path for r in routes if hasattr(r.endpoint, _COUNTS_SIGN_IN)}
        for route in routes:
            owners[route.endpoint] = surface.owner
            entry = registry.is_entry_route(
                facet=facet.code,
                owner=surface.owner,
                surface=surface.contribution.code,
                route_name=route.name,
            )
            if signs_in and not entry:
                continue
            open_to_all.add(route.endpoint)
            reference = WebRouteRef(
                surface.owner, surface.contribution.code, route.name
            )
            if (
                hasattr(route.endpoint, _COUNTS_SIGN_IN)
                # the page of a counted form, and ending a session
                or (reference == facet.login_route and route.path in counted)
                or reference == facet.logout_route
            ):
                sign_in.add(route.endpoint)
    return owners, open_to_all, sign_in


_REFUSED: Final = "open_page_refused"
#: On the request of a declared open page: the error handlers say no reasons.
OPEN_PAGE: Final = "open_page"


def refused(request: Request) -> int | None:
    """The status a ``route_answers`` page has to refuse this call with: 413
    too large, 429 too often, 503 it cannot be counted; ``None``: go on."""
    return getattr(request.state, _REFUSED, None)


_APPLICATION: Final = "the application"


def _kernels(endpoint: Any) -> bool:
    name = getattr(endpoint, "__module__", "") or ""
    return name == "dotmac_kernel" or name.startswith("dotmac_kernel.")


def check_open_pages(
    app: Any,
    manifests: Iterable[Any],
    public_paths: Sequence[str],
    *,
    registry: Any = None,
    web_enabled: bool = True,
    documentation: Collection[str] = (),
    unguarded: Collection[str] = (),
) -> Table:
    """After every router is in place, and again when the application starts:
    the declared pages ready to apply, or a refusal naming every open route
    nobody declared. Judged: every served route but the kernel's own and file
    mounts. A route the application added itself has no module to declare it,
    so it is signed in, an exact public path, or refused."""
    from dotmac_kernel.effective_routes import iter_effective_routes
    from dotmac_kernel.middleware.csrf import require_csrf
    from dotmac_kernel.platform_auth import require_platform_admin
    from dotmac_kernel.route_guards import _calls
    from dotmac_kernel.signed_in import (
        HEADER_AUTHENTICATED_ATTR,
        SIGNED_IN_GUARD_ATTR,
    )

    owners, web_open, sign_in = _web_routes(registry)
    web_pages = set(owners)
    declared: dict[tuple[str, str], tuple[str, OpenPage]] = {}
    faults: list[str] = []
    for manifest in manifests:
        for router in manifest.api_routers:
            for route in iter_effective_routes(router.routes):
                if isinstance(route.original, APIWebSocketRoute):
                    faults.append(
                        f"{manifest.code}: websocket {route.path}: "
                        "nothing can guard one yet"
                    )
                elif isinstance(route.original, APIRoute):
                    owners[route.original.endpoint] = manifest.code
        for page in manifest.open_pages:
            key = (page.method, page.path)
            if key in declared:
                raise OpenPageError(f"open page {key} is declared twice")
            declared[key] = (manifest.code, page)
    found: set[tuple[str, str]] = set()
    for route in iter_effective_routes(app.routes):
        original = route.original
        if isinstance(original, Mount):  # files
            continue
        if not isinstance(original, APIRoute):
            # the application's own: no module owns it, so none can declare it
            endpoint = getattr(original, "endpoint", None)
            if route.path not in documentation and not _kernels(endpoint):
                faults.append(
                    f"the application: {type(original).__name__} {route.path}: "
                    "nothing can guard one"
                )
            continue
        if original.endpoint not in owners and _kernels(original.endpoint):
            continue
        code = owners.get(original.endpoint, _APPLICATION)
        if code != _APPLICATION and type(original) is not APIRoute:
            faults.append(f"{code}: {route.path} has a route class of its own")
            continue
        calls = list(_calls(route.dependant))
        if original.endpoint in sign_in or (
            # a web page is open or not by its facet
            registry is not None
            and original.endpoint in web_pages
            and original.endpoint not in web_open
        ):
            continue
        if (
            route.path in public_paths
            or require_platform_admin in calls
            or any(
                getattr(call, SIGNED_IN_GUARD_ATTR, False)
                or getattr(call, HEADER_AUTHENTICATED_ATTR, False)
                for call in calls
            )
        ):
            continue
        for method in sorted(set(route.methods or ()) - {"HEAD", "OPTIONS"}):
            if code == _APPLICATION and f"{method} {route.path}" in unguarded:
                continue
            said = declared.get((method, route.path))
            if said is None or said[0] != code:
                faults.append(f"{code}: {method} {route.path} is open and undeclared")
                continue
            found.add((method, route.path))
            if said[1].form == "csrf" and require_csrf not in calls:
                faults.append(f"{code}: {method} {route.path} checks no form token")
            if said[1].form == "visitor_key" and not any(
                getattr(call, _CHECKS_KEY, False) for call in calls
            ):
                faults.append(f"{code}: {method} {route.path} checks no visitor's key")
    if web_enabled:  # else its web pages aren't there to be found
        faults += [
            f"{declared[key][0]}: {key[0]} {key[1]} is declared and not an open route"
            for key in sorted(set(declared) - found)
        ]
    if faults:
        raise OpenPageError("; ".join(sorted(faults)))
    return [
        (method, compile_path(path)[0], page)
        for (method, path), (_, page) in declared.items()
    ]


def _limits(request: Request, page: OpenPage) -> list[tuple[str, int, int]]:
    from dotmac_kernel.middleware.csrf import CSRF_COOKIE, CSRF_HOST_COOKIE

    limits = [("address:{address}", *page.per_address)]
    cookie = request.cookies.get(CSRF_HOST_COOKIE) or request.cookies.get(CSRF_COOKIE)
    if page.per_visitor is not None and cookie:
        digest = hashlib.sha256(cookie.encode()).hexdigest()[:32]
        limits.append((f"visitor:{digest}", *page.per_visitor))
    return limits


def _over(request: Request, page: OpenPage) -> bool | None:
    """Over the limit, counted by all processes; ``None``: it cannot count."""
    from dotmac_kernel.middleware.rate_limit import public_page_over_limit

    what = f"open:{page.method}:{page.path}"
    try:
        return public_page_over_limit(request, what, _limits(request, page))
    except Exception:  # whatever stops the counting, the page's own value says
        logger.warning("open page %s: the shared counter can't count", page.path)
        return None


def _over_here(store: Any, request: Request, page: OpenPage) -> bool:
    """The same limits, halved, counted in this process alone."""
    from dotmac_kernel.middleware.rate_limit import trusted_client_address

    address = trusted_client_address(request)
    tenant = getattr(request.state, "tenant", None)
    prefix = f"{tenant.id if tenant else 'platform'}:{page.method}:{page.path}:"
    over = False
    for name, tries, seconds in _limits(request, page):
        limit = max(1, tries // 2)
        key = prefix + name.replace("{address}", address)
        count, _ = store.hit(key, time.monotonic(), window_seconds=seconds, limit=limit)
        over = over or count > limit
    return over


class OpenPagesMiddleware:
    """Applies the declarations. The innermost middleware, so the organisation
    and the client's address are known."""

    def __init__(self, app: ASGIApp, *, table: Table) -> None:
        self.app = app
        self.table = table  # filled once the routes are checked
        self._here: Any = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        page = None
        if scope["type"] == "http":
            method = "GET" if scope["method"] == "HEAD" else scope["method"]
            path = scope["path"].removeprefix(scope.get("root_path", "")) or "/"
            page = next(
                (p for m, at, p in self.table if m == method and at.match(path)),
                None,
            )
        if page is None:
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})[OPEN_PAGE] = True
        request = Request(scope)
        status = None
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > page.max_bytes:
            status = 413
        else:
            over = await run_in_threadpool(_over, request, page)
            if over is None and page.uncounted == "allow":
                if self._here is None:
                    from dotmac_kernel.middleware.rate_limit import MemoryStore

                    self._here = MemoryStore()
                # on the event loop: the store is not made for threads
                over = _over_here(self._here, request, page)
            if over:
                status = 429
            elif over is None and page.uncounted == "refuse":
                status = 503
        if page.route_answers:
            if status is not None:
                scope.setdefault("state", {})[_REFUSED] = status
        elif status is not None:
            words = {413: "Too large", 429: "Try again later"}
            answer = words.get(status, "Try again shortly")
            await PlainTextResponse(answer, status_code=status)(scope, receive, send)
            return
        got = 0

        async def limited() -> Message:
            nonlocal got
            message = await receive()
            got += len(message.get("body", b""))
            if got > page.max_bytes:
                logger.warning("open page %s: more was sent than it takes", page.path)
                return {"type": "http.disconnect"}
            return message

        # a route that answers its own refusals bounds what it reads
        incoming: Receive = receive if page.route_answers else limited
        if page.form == "visitor_key":  # counted above; unread by the route
            scope["headers"] = [
                (name, value)
                for name, value in scope["headers"]
                if name.lower() not in _CREDENTIALS
            ]

        async def uncached(message: Message) -> None:
            if page.personal and message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", ())
                    if k.lower() != b"cache-control"
                ]
                message["headers"] = [*headers, (b"cache-control", b"no-store")]
            await send(message)

        await self.app(scope, incoming, uncached)


__all__ = [
    "FORMS",
    "OpenPage",
    "OpenPageError",
    "OpenPagesMiddleware",
    "Table",
    "check_open_pages",
    "checks_visitor_key",
    "counts_sign_in",
    "refused",
]
