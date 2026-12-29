"""Structured error handlers (ported pattern from dotmac_sub app/errors.py),
with HTML content negotiation for browser clients.

`envelope()`/`_envelope` build the ONE error body shape used everywhere in
the app — these FastAPI handlers and the hand-built ASGI middleware responses
(tenant resolver and rate limit). `_negotiate()` is the single
place that decides JSON vs. branded HTML for that envelope; every handler
below routes through it rather than constructing its own `JSONResponse`, so
adding a new error type can never accidentally skip HTML negotiation. CSRF is
an explicit FastAPI dependency and raises its exact exception into this same
handler layer.

Negotiation rule (deliberately simple — see module docstring in the task
brief): a request "prefers HTML" iff `"text/html" in Accept-header`. HTMX
requests send `Accept: text/html, */*` for both full-page and `hx-*`
fragment swaps, so they get the branded HTML page too — correct here, since
an HTML error page IS a valid swap target (unlike a success fragment, which
would need `hx-target`-specific partials this task doesn't add). API clients
that ask for `application/json` (no `text/html` substring) always get the
byte-identical JSON envelope, unchanged from before this task.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from functools import partial
from typing import Any
from urllib.parse import quote
from uuid import uuid4
from weakref import WeakKeyDictionary

import anyio
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    DomainError,
    ForbiddenError,
    NotFoundError,
    ReferencedError,
    UnauthorizedError,
)
from dotmac_kernel.logging import request_id_var
from dotmac_kernel.open_pages import OPEN_PAGE
from dotmac_kernel.signed_in import known_signed_out
from dotmac_kernel.templating import render

# NOTE: `WebAuthRedirect` is deliberately NOT imported here at module scope —
# see the function-local import inside `register_error_handlers` below for
# why (avoids transitively building `dotmac_kernel.db`'s engine at module-import
# time from whatever `DATABASE_URL` happens to be set).

logger = logging.getLogger(__name__)

_TO_A_STRANGER = "That could not be done."

# Stable machine-readable slugs for bare HTTPExceptions (raised by FastAPI
# internals, auth dependencies, and any leftover route-level raises).
_STATUS_SLUGS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
}

# Every status this app has a dedicated branded template for. A status
# outside this map (e.g. 405, 429, 418) still gets a branded HTML page via
# the >=500/else fallback below — never a raw stack trace or blank page —
# just not a status-specific one (there's no meaningful copy difference for
# "method not allowed" vs. generic "bad request").
_HTML_TEMPLATES = {
    400: "errors/400.html",
    401: "errors/401.html",
    403: "errors/403.html",
    404: "errors/404.html",
    409: "errors/409.html",
    422: "errors/422.html",
    500: "errors/500.html",
}


#: The envelope's ``code``, on every error answer.
ERROR_CODE_HEADER = "X-Error-Code"


def envelope(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "details": details,
        "request_id": request_id_var.get(),
    }


_envelope = envelope  # backwards-compatible private alias


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


def render_error(
    request: Request, status_code: int, env: dict[str, Any]
) -> HTMLResponse:
    """Render the branded HTML error page for `status_code` from `env`.

    Matches the `render_error(request, status, envelope) -> HTMLResponse`
    interface named in the task brief. `_negotiate` (below) is the JSON-vs-
    HTML decision point and delegates its HTML branch here; call this
    directly only when the caller already knows it wants HTML unconditionally
    (e.g. a future route-level handler outside FastAPI's exception-handler
    machinery).

    MUST NEVER call get_request_branding — reads request.state only. If
    branding resolution fails upstream, the error page falls back to the
    static brand via the Jinja2 global (no-recursion invariant, pinned by
    test_load_branding_failure_yields_static_branded_error_page).
    """
    # "csrf_failed" gets its own dedicated copy (errors/csrf.html) regardless
    # of status code — it's a 403 like any bare-forbidden HTTPException, but
    # the CSRF-specific explanation ("session expired", "try refreshing")
    # is more actionable than the generic 403 page for this one code.
    if env.get("code") == "csrf_failed":
        template = "errors/csrf.html"
    else:
        fallback = "errors/500.html" if status_code >= 500 else "errors/400.html"
        template = _HTML_TEMPLATES.get(status_code, fallback)
    return render(
        request,
        template,
        {
            "code": env.get("code"),
            "message": env.get("message"),
            "request_id": env.get("request_id"),
            "status_code": status_code,
        },
        status_code=status_code,
    )


def _negotiate(
    request: Request,
    status_code: int,
    env: dict[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """The single JSON-vs-HTML decision point for every error response.

    `env` is always the same envelope dict `envelope()` builds — HTML
    rendering shows exactly those fields (`code`, `message`, `request_id`),
    it never forks the envelope shape (see module docstring / SoT note in
    `dotmac_kernel.errors`'s docstring).
    """
    # For a page's script, which must say why its request was refused.
    headers = {**(headers or {}), ERROR_CODE_HEADER: str(env["code"])}
    if not _wants_html(request):
        return JSONResponse(status_code=status_code, content=env, headers=headers)

    try:
        response = render_error(request, status_code, env)
    except Exception:
        logger.exception("Error-page render failed; falling back to JSON envelope")
        return JSONResponse(status_code=status_code, content=env, headers=headers)

    for key, value in headers.items():
        response.headers[key] = value
    return response


#: Error pages drawn at one moment, per event loop.
ERROR_PAGE_THREADS = 4
_threads: WeakKeyDictionary[asyncio.AbstractEventLoop, anyio.CapacityLimiter] = (
    WeakKeyDictionary()
)


def _own_threads() -> anyio.CapacityLimiter:
    loop = asyncio.get_running_loop()
    if loop not in _threads:
        _threads[loop] = anyio.CapacityLimiter(ERROR_PAGE_THREADS)
    return _threads[loop]


async def _answer(
    request: Request,
    status_code: int,
    env: dict[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """`_negotiate` for a handler. A page may read a menu from the database, so it
    is drawn in a worker thread: drawn here, it would hold up every visitor. The
    threads are its own: an app may have few, and its pages need those."""
    if not _wants_html(request):
        return _negotiate(request, status_code, env, headers=headers)
    draw = partial(_negotiate, request, status_code, env, headers=headers)
    return await anyio.to_thread.run_sync(draw, limiter=_own_threads())


def register_error_handlers(app: FastAPI) -> None:
    # Lazy, function-local import — NOT at module top. `dotmac_kernel.web_deps`
    # imports `dotmac_kernel.deps`/`.db`, and `dotmac_kernel.db` builds a real
    # SQLAlchemy engine from `settings.database_url` at MODULE IMPORT TIME
    # (see the backlog entry "Lazy engine construction in dotmac_kernel.db" in
    # docs/superpowers/phase2-backlog.md — this deferred import works around
    # that same eager-construction issue rather than fixing it at the root).
    # Deferring the import means the eager database engine in `web_deps` is only
    # resolved when an application is constructed, rather than when this
    # otherwise database-free response module is imported.
    from dotmac_kernel.middleware.csrf import CSRFValidationError
    from dotmac_kernel.web_deps import WebAuthRedirect

    def signed_out() -> Response:
        """For a page's script. htmx follows a redirect and would put the whole
        sign-in page inside the open one; the page says it, and keeps what was
        typed."""
        return JSONResponse(
            status_code=401,
            content=_envelope("signed_out", "Signed out"),
            headers={ERROR_CODE_HEADER: "signed_out", "Cache-Control": "no-store"},
        )

    @app.exception_handler(CSRFValidationError)
    async def _csrf_failed(request: Request, exc: CSRFValidationError) -> Response:
        if "hx-request" in request.headers and known_signed_out(request):
            return signed_out()
        return await _answer(
            request, 403, _envelope("csrf_failed", "CSRF check failed")
        )

    @app.exception_handler(WebAuthRedirect)
    async def _web_auth_redirect(request: Request, exc: WebAuthRedirect) -> Response:
        if "hx-request" in request.headers:
            return signed_out()
        # Real 302 redirect to the login page — NOT routed through
        # `_negotiate` (that's for JSON-vs-HTML error *bodies*; a redirect
        # has no body to negotiate). `next_url` is quoted into the query
        # string; `safe_next_url` (dotmac_kernel.web_deps) already constrains
        # what `next_url` can be when it originates from a user-supplied
        # `next` query param, but this handler quotes unconditionally since
        # `request.url.path` (the other caller) also needs safe encoding.
        login_path = exc.login_path
        if login_path is None:
            route_name = getattr(request.scope.get("route"), "name", "")
            if isinstance(route_name, str) and route_name.startswith("web:"):
                parts = route_name.split(":", 4)
                registry = getattr(request.app.state, "web_surface_registry", None)
                if len(parts) == 5 and registry is not None:
                    login_path = registry.login_path(request, parts[1])
        login_path = login_path or "/admin/login"
        separator = "&" if "?" in login_path else "?"
        return RedirectResponse(
            url=f"{login_path}{separator}next={quote(exc.next_url, safe='')}",
            status_code=302,
        )

    @app.exception_handler(NotFoundError)
    async def _not_found(request: Request, exc: NotFoundError) -> Response:
        return await _answer(request, 404, _envelope("not_found", str(exc)))

    async def to_a_stranger(
        request: Request, status: int, code: str, exc: Exception
    ) -> Response:
        """On a page open before sign-in nobody is told why: who works here,
        what exists and which state it has isn't a stranger's to read. A page
        says what was filled in wrongly itself; the rest goes to the log."""
        logger.info("refused on an open page: %s", exc)
        return await _answer(request, status, _envelope(code, _TO_A_STRANGER))

    @app.exception_handler(BadRequestError)
    async def _bad_request(request: Request, exc: BadRequestError) -> Response:
        if getattr(request.state, OPEN_PAGE, False):
            return await to_a_stranger(request, 400, "bad_request", exc)
        return await _answer(request, 400, _envelope("bad_request", str(exc)))

    @app.exception_handler(ConflictError)
    async def _conflict(request: Request, exc: ConflictError) -> Response:
        if getattr(request.state, OPEN_PAGE, False):
            return await to_a_stranger(request, 409, "conflict", exc)
        return await _answer(request, 409, _envelope(exc.code, str(exc)))

    @app.exception_handler(OperationalError)
    async def _ended_for_another(request: Request, exc: OperationalError) -> Response:
        # the database ended this save so that another could finish, or would
        # not wait for its lock: nothing is half done, and it may be tried again
        if getattr(exc.orig, "sqlstate", None) not in ("40P01", "55P03"):
            raise exc
        return await _answer(
            request,
            409,
            _envelope("busy", "Someone else is changing this. Try again."),
        )

    @app.exception_handler(UnauthorizedError)
    async def _unauthorized(request: Request, exc: UnauthorizedError) -> Response:
        return await _answer(request, 401, _envelope("unauthorized", str(exc)))

    @app.exception_handler(ForbiddenError)
    async def _forbidden(request: Request, exc: ForbiddenError) -> Response:
        return await _answer(request, 403, _envelope("forbidden", str(exc)))

    @app.exception_handler(DomainError)
    async def _domain(request: Request, exc: DomainError) -> Response:
        logger.exception("Unhandled DomainError")
        return await _answer(
            request, 500, _envelope("internal_error", "Internal error")
        )

    # Its own handler, not the catch-all: that one runs outside the middleware
    # that holds the request's number, so its page shows none.
    @app.exception_handler(ReferencedError)
    async def _referenced(request: Request, exc: ReferencedError) -> Response:
        env = _envelope("internal_error", "Internal error")
        env["request_id"] = exc.reference
        return await _answer(request, 500, env)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        code = _STATUS_SLUGS.get(exc.status_code, "http_error")
        return await _answer(
            request,
            exc.status_code,
            envelope(code, str(exc.detail)),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> Response:
        safe = [
            {"loc": [str(p) for p in e.get("loc", [])], "msg": str(e.get("msg", ""))}
            for e in exc.errors()
        ]
        return await _answer(
            request, 422, _envelope("validation_error", "Validation failed", safe)
        )

    @app.exception_handler(Exception)
    async def _catch_all(request: Request, exc: Exception) -> Response:
        # this handler runs outside the request-id middleware, so the number it
        # put on the request is bound again: log and page show the same one
        reference = getattr(request.state, "request_id", None) or str(uuid4())
        token = request_id_var.set(reference)
        try:
            logger.exception("Unhandled exception")
            return await _answer(
                request, 500, _envelope("internal_error", "Internal error")
            )
        finally:
            request_id_var.reset(token)


__all__ = [
    "register_error_handlers",
]
