"""Start-up checks that keep the save-before-answer guarantee honest.

`request_sessions` commits on a stack FastAPI closes between building the
response and sending it. That depends on FastAPI internals, so the kernel
refuses to start where the guarantee cannot be kept:

1. `check_fastapi_supported`: FastAPI 0.118 to 0.120 have no earlier stack and
   anything from 0.141 is untested.
2. `run_save_timing_probe`: a tiny private app with a stand-in session (no
   database, no process-wide listener) is sent a request through the real
   adapter; the commit must precede the response start, and a failing commit must
   give an error and no success signal. The deliberate failure is answered inside
   the probe app, so nothing reaches error tracking. It runs in the lifespan of
   the app `create_app` builds; an app mounted inside another does not run it.
   Exposed through `dotmac_kernel.testing` for an adopter's CI.
3. `check_route_sessions` (best effort): no route declares a kernel session with
   `scope="function"` (it could close while a guard still shares it), no
   server-sent-events route takes a kernel session directly, no `frontend(...)`
   route sits behind a kernel session, no route takes the runtime's own
   `request_session` / `platform_request_session` as a dependency, and no
   application `yield` dependency opens a request session without the helper.
   A session opened through some other helper function is not seen.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import sys
from collections.abc import Callable, Iterator, MutableMapping
from typing import Any

import fastapi
from fastapi import Depends, FastAPI
from fastapi.requests import HTTPConnection
from fastapi.responses import JSONResponse, RedirectResponse

from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.request_sessions import (
    FASTAPI_INNER_STACK_FIRST_MINOR,
    fastapi_minor,
    serve_request_session,
)
from dotmac_kernel.session_runtime import DatabaseRuntime, _boundary_session

__all__ = [
    "SaveTimingProbeError",
    "check_fastapi_supported",
    "check_route_sessions",
    "run_probe_blocking",
    "run_save_timing_probe",
]

#: First FastAPI line that is closed after the send again, with an inner stack.
_INNER_STACK_RETURNS = 121
#: The first minor version nobody has tested.
_TESTED_CEILING = 141


class SaveTimingProbeError(RuntimeError):
    """The in-memory probe saw a commit after the response start, or a success
    answer for a failed commit."""


def _minor(version: str) -> tuple[int, int]:
    parts = version.split(".")
    return int(parts[0]), int(parts[1])


def check_fastapi_supported(version: str | None = None) -> None:
    """Refuse a FastAPI version on which the commit cannot precede the answer."""
    version = version or fastapi.__version__
    try:
        major, minor = _minor(str(version))
    except (ValueError, IndexError):
        # Cannot tell which line this is. Not refused here: the start-up probe
        # still proves the commit order on whatever is installed.
        return
    if (major, minor) >= (0, _TESTED_CEILING):
        raise RuntimeError(
            f"FastAPI {version} is newer than the tested range "
            f"(below 0.{_TESTED_CEILING}); "
            "the request-session commit relies on FastAPI internals"
        )
    if (
        (0, FASTAPI_INNER_STACK_FIRST_MINOR)
        <= (major, minor)
        < (0, _INNER_STACK_RETURNS)
    ):
        raise RuntimeError(
            f"FastAPI {version} closes request dependencies after the response is "
            "sent and has no earlier stack, so a request session cannot be committed "
            "before the answer; use 0.111 to 0.117 or "
            f"0.{_INNER_STACK_RETURNS} and later"
        )


# ── the probe ───────────────────────────────────────────────────────────────

_SUCCESS_MARKER = b"x-probe-saved"


class _ProbeCommitFailure(Exception):
    """The deliberate failure of the probe's second request."""


class _ProbeSession:
    """Stands in for a session: records the commit, touches no database and no
    process-wide session listener."""

    expire_on_commit = True
    new: tuple[()] = ()
    dirty: tuple[()] = ()
    deleted: tuple[()] = ()

    def __init__(self, events: list[str], fail: bool) -> None:
        self._events = events
        self._fail = fail

    def commit(self) -> None:
        self._events.append("commit")
        if self._fail:
            raise _ProbeCommitFailure

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None

    def in_transaction(self) -> bool:
        return False


class _ProbeRuntime:
    def __init__(self, events: list[str], fail: bool) -> None:
        self._events = events
        self._fail = fail

    def request_session(self, tenant_id: object) -> Iterator[Any]:
        yield from _boundary_session(_ProbeSession(self._events, self._fail))  # type: ignore[arg-type]


def _probe_app(events: list[str], fail: bool) -> FastAPI:
    runtime = _ProbeRuntime(events, fail)

    def session(connection: HTTPConnection) -> Iterator[Any]:
        yield from serve_request_session(connection, runtime, None)  # type: ignore[arg-type]

    app = FastAPI()

    @app.exception_handler(_ProbeCommitFailure)
    def _answer(_request: Any, _exc: _ProbeCommitFailure) -> JSONResponse:
        # Answered inside the probe app: nothing reaches error tracking.
        return JSONResponse({"error": "probe"}, status_code=500)

    @app.get("/probe")
    def route(db: Any = Depends(session)) -> RedirectResponse:
        return RedirectResponse("/saved", status_code=303)

    return app


async def _send(app: FastAPI, events: list[str]) -> int | None:
    status: list[int] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])
            names = {k.lower() for k, _ in message["headers"]}
            events.append("start-with-location" if b"location" in names else "start")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "path": "/probe",
        "raw_path": b"/probe",
        "query_string": b"",
        "headers": [],
        "scheme": "http",
        "server": ("probe", 80),
        "client": ("127.0.0.1", 1),
        "root_path": "",
    }
    # An unhandled error is the very answer being probed: ignore the re-raise.
    with contextlib.suppress(Exception):
        await app(scope, receive, send)
    return status[0] if status else None


async def run_save_timing_probe() -> None:
    """Prove, on the installed FastAPI, that a commit precedes the response
    start and that a failed commit never sends the success answer.

    Raises `SaveTimingProbeError`. Needs a running event loop (use it from the
    lifespan or `asyncio.run`).
    """
    ok_events: list[str] = []
    app = _probe_app(ok_events, False)
    status = await _send(app, ok_events)
    if status != 303 or ok_events != ["commit", "start-with-location"]:
        raise SaveTimingProbeError(
            f"the request session did not commit before the response started: "
            f"status {status}, order {ok_events}"
        )
    bad_events: list[str] = []
    app = _probe_app(bad_events, True)
    status = await _send(app, bad_events)
    if status != 500 or "start-with-location" in bad_events:
        raise SaveTimingProbeError(
            f"a failed commit still produced a success answer: status {status}, "
            f"order {bad_events}"
        )


# ── route checks ────────────────────────────────────────────────────────────


def _kernel_session_calls() -> frozenset[Callable[..., Any]]:
    from dotmac_kernel import deps

    calls: set[Callable[..., Any]] = {deps.get_db, deps.get_platform_db}
    kdb = sys.modules.get("dotmac_kernel.db")
    if kdb is not None:  # absent or strict-form: never import it here
        for name in ("get_db", "get_platform_db"):
            found = kdb.__dict__.get(name)
            if found is not None:
                calls.add(found)
    return frozenset(calls)


def _walk(dependant: Any) -> Iterator[Any]:
    for sub in getattr(dependant, "dependencies", ()):
        yield sub
        yield from _walk(sub)


def _opens_session_by_hand(call: Callable[..., Any]) -> bool:
    if not inspect.isgeneratorfunction(call) and not inspect.isasyncgenfunction(call):
        return False
    code = getattr(inspect.unwrap(call), "__code__", None)
    if code is None:
        return False
    names = set(code.co_names)
    opens = bool(names & {"request_session", "platform_request_session"})
    helped = bool(names & {"serve_request_session", "serve_platform_request_session"})
    return opens and not helped


_RUNTIME_SESSION_METHODS = frozenset({"request_session", "platform_request_session"})


def _is_runtime_session_method(call: Any) -> bool:
    """A `DatabaseRuntime` request-session method used as a dependency: bound
    method, subclass override, or wrapped in `functools.partial`."""
    while isinstance(call, functools.partial):
        call = call.func
    return (
        inspect.ismethod(call)
        and isinstance(call.__self__, DatabaseRuntime)
        and call.__name__ in _RUNTIME_SESSION_METHODS
    )


def _frontend_dependants(app: FastAPI) -> Iterator[Any]:
    """Dependants of served frontend routes (including included routers).

    These low-priority routes are not in `app.routes`' effective walk, so they
    are reached through the router's own low-priority iterator when it exists.
    """
    iterate = getattr(app.router, "_iter_low_priority_routes", None)
    if iterate is None:
        return
    for candidate in iterate():
        dependant = getattr(candidate, "dependant", None)
        call = getattr(dependant, "call", None)
        if getattr(call, "__name__", "") == "_frontend_dependency_endpoint":
            yield dependant


def check_route_sessions(app: FastAPI) -> None:
    """Refuse routes on which the commit guarantee cannot hold. Walks the
    effective routes (included routers too); mounted sub-apps are not walked."""
    kernel = _kernel_session_calls()
    problems: list[str] = []
    new_fastapi = fastapi_minor() >= (0, FASTAPI_INNER_STACK_FIRST_MINOR)
    for effective in iter_effective_routes(app.routes):
        dependant = getattr(effective.effective, "dependant", None) or getattr(
            effective.original, "dependant", None
        )
        if dependant is None:
            continue
        path = effective.path
        for sub in _walk(dependant):
            call = getattr(sub, "call", None)
            if call in kernel and getattr(sub, "scope", None) == "function":
                problems.append(
                    f"{path}: a kernel session dependency declared with "
                    "scope='function' could close while a guard still shares it"
                )
            if new_fastapi and _is_runtime_session_method(call):
                problems.append(
                    f"{path}: DatabaseRuntime.request_session / "
                    "platform_request_session used directly as a dependency; "
                    "use serve_request_session / serve_platform_request_session"
                )
            if new_fastapi and call is not None and call not in kernel:
                if _opens_session_by_hand(call):
                    problems.append(
                        f"{path}: dependency {getattr(call, '__name__', call)!r} "
                        "opens a request session without serve_request_session / "
                        "serve_platform_request_session"
                    )
        is_sse = getattr(effective.effective, "is_sse_stream", False) or getattr(
            effective.original, "is_sse_stream", False
        )
        if is_sse:
            for sub in getattr(dependant, "dependencies", ()):
                if getattr(sub, "call", None) in kernel:
                    problems.append(
                        f"{path}: a server-sent-events endpoint starts before the "
                        "request commit and must not take a kernel session directly"
                    )
    for dependant in _frontend_dependants(app):
        if any(getattr(sub, "call", None) in kernel for sub in _walk(dependant)):
            problems.append(
                "a frontend route behind a kernel session dependency: its files "
                "are sent before the commit"
            )
    if problems:
        raise RuntimeError(
            "request session start-up check failed: " + "; ".join(sorted(set(problems)))
        )


def run_probe_blocking() -> None:
    """The probe for a caller with no event loop (a script, a sync test)."""
    asyncio.run(run_save_timing_probe())
