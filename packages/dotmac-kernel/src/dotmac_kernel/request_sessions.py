"""The web adapter for request sessions: one session per routed call, committed
before the response starts.

`DatabaseRuntime.request_session` / `platform_request_session` stay free of
FastAPI. This module is the ONLY place that knows how FastAPI closes
dependencies, and it serves all four kernel session dependencies
(`dotmac_kernel.db.get_db`, `.get_platform_db`, `dotmac_kernel.deps.get_db`,
`.get_platform_db`). A product that writes its own adapter should call these two
generators instead of the runtime's, so it inherits both behaviours.

## Commit before the response starts

On FastAPI 0.121 and later a request-scoped `yield` dependency closes AFTER the
response was sent. FastAPI keeps a second, inner stack
(`scope["fastapi_function_astack"]`) that closes after the endpoint returned and
the response object was built, and before it is sent. This adapter registers the
commit on that stack. A failed commit then raises out of the stack, the built
response (status, cookies, `HX-Redirect`) is thrown away, and the normal error
handlers answer.

* FastAPI 0.111 to 0.117 close request-scoped dependencies before the response
  is returned, so for routes that return a response the session commits at that
  point; nothing is registered on a stack.
* FastAPI 0.118 to 0.120 have no earlier stack. They are refused by `create_app`
  and, here, a routed HTTP request on them refuses to run.

The promise covers routes that return a response. The body of a generator
endpoint, or a write made while a response body is produced, runs after the
response has started and is committed at the end of the request, with no promise
to the client.

The key is a private FastAPI name. `create_app` runs a start-up probe that sends
a request through a tiny private app and requires the commit before the response
start, so a FastAPI change that removes it stops the application from starting.

## One session per request

The session is stored in the request scope under `(runtime, plane, tenant id)`
with the routed call it belongs to (FastAPI's inner stack, or the matched route
below 0.118). A second kernel session dependency of the same routed call,
whichever import path it came through and whether or not its cache is disabled,
gets the stored one while it is still open. The tenant id is part of the key, so
a session is never shared across tenants. A dependency called outside a routed
call (middleware, a stream, a background task) gets its own session, which is not
stored.

## Discarded responses

When the commit fails, the built response is discarded: it is never sent, its
body is never read and its background tasks never run. The kernel cannot close
anything the response owns, and an unstarted generator's `finally` never runs.
A resource opened before the response was returned and closed only inside the
response body must be owned by a request-scoped `yield` dependency, or opened
inside the generator. See `COMPATIBILITY.md`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import anyio
import anyio.to_thread
import fastapi
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from dotmac_kernel.session_runtime import (
    DatabaseRuntime,
    abort_request_session,
    commit_request_session,
    request_session_state,
)

__all__ = [
    "FUNCTION_STACK_KEY",
    "FASTAPI_INNER_STACK_FIRST_MINOR",
    "fastapi_minor",
    "serve_platform_request_session",
    "serve_request_session",
]

#: FastAPI's private scope key for the stack that closes between building the
#: response and sending it (0.121 and later).
FUNCTION_STACK_KEY = "fastapi_function_astack"
#: Where requests on FastAPI 0.118 and later have no earlier stack to use.
FASTAPI_INNER_STACK_FIRST_MINOR = 118
_STORE_KEY = "dotmac_kernel.request_sessions"
_log = logging.getLogger(__name__)


def fastapi_minor() -> tuple[int, int]:
    """The installed FastAPI as (major, minor); unreadable counts as newest."""
    try:
        parts = str(fastapi.__version__).split(".")
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return (999, 0)


def _http_scope(connection: Any) -> dict[str, Any] | None:
    """The scope of a real HTTP request, else None (direct call, mock, websocket)."""
    scope = getattr(connection, "scope", None)
    if isinstance(scope, dict) and scope.get("type") == "http":
        return scope
    return None


async def _commit_and_wait(db: Session) -> None:
    """Commit on a private one-slot thread and wait for it to end.

    The wait is shielded from anyio cancellation and absorbs native ones; a
    cancel that arrived is re-raised only after the commit has ended. The
    commit thread, not this task, owns the session while it commits: if every
    task is cancelled at once (a process stop) and this wait ends early, a
    close requested meanwhile is handed to the commit thread by the boundary.
    """
    helper = asyncio.ensure_future(
        anyio.to_thread.run_sync(
            commit_request_session, db, limiter=anyio.CapacityLimiter(1)
        )
    )
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not helper.done():
            try:
                await asyncio.wait({helper})
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
    if cancelled is None:
        helper.result()  # a failed commit raises here
        return
    if not helper.cancelled() and helper.exception() is not None:
        _log.warning(
            "request session commit failed while the request was being cancelled",
            exc_info=helper.exception(),
        )
    raise cancelled


_CLOSED_KEY = "dotmac_kernel.request_sessions.closed"


def _commit_on_inner_stack(
    db: Session, scope: dict[str, Any], stack: Any
) -> Callable[..., Any]:
    async def _exit(exc_type: Any, _exc: Any, _tb: Any) -> bool:
        # From here the stack no longer commits anything pushed onto it: a
        # session opened by hand later (a stream, a background task) is separate.
        scope.setdefault(_CLOSED_KEY, []).append(stack)
        if exc_type is not None:
            abort_request_session(db)
            return False
        # A private one-slot limiter, new per call: the shared worker threads
        # may all be waiting on a lock or connection this very commit releases.
        await _commit_and_wait(db)
        return False

    return _exit


def _owner_of_this_call(scope: dict[str, Any]) -> tuple[Any, bool]:
    """What identifies the routed call a dependency is being solved for.

    Returns (token, needs_stack): the inner stack object on FastAPI 0.121 and
    later, the matched route below 0.118, else None (not inside a routed call:
    middleware, a mounted sub-application's middleware, a hand-made call).
    """
    stack = scope.get(FUNCTION_STACK_KEY)
    if stack is not None:
        if any(stack is closed for closed in scope.get(_CLOSED_KEY, ())):
            return None, False
        return stack, True
    route = scope.get("route")
    routed = isinstance(route, APIRoute)
    if fastapi_minor() < (0, FASTAPI_INNER_STACK_FIRST_MINOR):
        return (route if routed else None), False
    if routed:
        # A FastAPI request handler is running but the stack that closes before
        # the send is missing: the guarantee cannot be kept.
        raise RuntimeError(
            "this FastAPI version gives no way to commit before the response "
            "starts; supported versions are 0.111 to 0.117 and 0.121 or later"
        )
    return None, False


def _serve(
    scope: dict[str, Any],
    runtime: DatabaseRuntime,
    plane: str,
    tenant_id: object | None,
    factory: Callable[[], Generator[Session, None, None]],
) -> Generator[Session, None, None]:
    token, needs_stack = _owner_of_this_call(scope)
    if token is None:
        # Not a dependency of a routed call: its own session, its own commit
        # when its own block ends. Never stored, never shared.
        yield from factory()
        return
    store: dict[Any, tuple[Session, Any]] = scope.setdefault(_STORE_KEY, {})
    key = (runtime, plane, tenant_id)
    found = store.get(key)
    if (
        found is not None
        and found[1] is token
        and request_session_state(found[0]) in ("open", None)
    ):
        yield found[0]
        return
    with contextmanager(factory)() as db:
        entry = (db, token)
        store[key] = entry
        try:
            if needs_stack:
                token.push_async_exit(_commit_on_inner_stack(db, scope, token))
            yield db
        finally:
            if store.get(key) is entry:
                del store[key]


def serve_request_session(
    connection: Any, runtime: DatabaseRuntime, tenant_id: object | None
) -> Generator[Session, None, None]:
    """The tenant session of this request: opened once, committed for the response."""
    scope = _http_scope(connection)
    if scope is None:
        yield from runtime.request_session(tenant_id)
        return
    yield from _serve(
        scope, runtime, "tenant", tenant_id, lambda: runtime.request_session(tenant_id)
    )


def serve_platform_request_session(
    connection: Any, runtime: DatabaseRuntime
) -> Generator[Session, None, None]:
    """The platform session of this request: opened once, committed for the response."""
    scope = _http_scope(connection)
    if scope is None:
        yield from runtime.platform_request_session()
        return
    yield from _serve(
        scope, runtime, "platform", None, lambda: runtime.platform_request_session()
    )
