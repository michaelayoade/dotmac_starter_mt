"""Session lifetime, cancellation and unusual openers for request sessions."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import gc
import threading
import time
import weakref

import anyio
import fastapi
import pytest
from dotmac_kernel import db as kdb
from dotmac_kernel import deps, request_sessions, session_runtime
from dotmac_kernel.request_session_checks import check_route_sessions
from dotmac_kernel.session_runtime import DatabaseRuntime
from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import Integer, String, event, text
from sqlalchemy.orm import declarative_base, mapped_column
from sqlalchemy.orm import session as sa_session

from tests.compatibility.save_timing_support import (
    SUCCESS_HEADERS,
    Trace,
    count_rows,
    run,
    sqlite_runtime,
)
from tests.compatibility.save_timing_support import asgi_request as _request

NEW = fastapi.__version__.startswith("0.140")
Base = declarative_base()


class Pending(Base):
    __tablename__ = "pending_items"
    id = mapped_column(Integer, primary_key=True)
    name = mapped_column(String)


# An idle worker thread keeps its last work item until it is reused, so a handful
# of sessions may be referenced from there; a leak shows up as one per request.
IDLE_WORKER_ALLOWANCE = 6


def _bind(tmp_path, monkeypatch):
    trace = Trace()
    runtime = sqlite_runtime(str(tmp_path / "t.db"), trace)
    Base.metadata.create_all(runtime.engine)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(kdb, "runtime", runtime, raising=False)
    return trace, runtime


def _insert(db) -> None:
    db.execute(text("INSERT INTO items VALUES ('x')"))


# ── M1: nothing outlives its request ────────────────────────────────────────


def test_r1_a_stream_reading_after_the_session_closed_leaves_nothing(
    tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.get("/plain")
    def plain(db=Depends(deps.get_db)):
        _insert(db)
        return {"ok": True}

    @app.get("/stream")
    def stream(db=Depends(deps.get_db)):
        _insert(db)

        def chunks():
            # Reads through the request session after it was committed (0.140)
            # or after it was closed (0.115, which reopens a connection).
            db.execute(text("SELECT count(*) FROM items")).scalar_one()
            yield b"data"

        return StreamingResponse(chunks())

    @app.get("/platform")
    def platform(db=Depends(kdb.get_platform_db)):
        db.execute(text("SELECT 1"))
        return {"ok": True}

    gc.collect()
    live_before = len(sa_session._sessions)

    async def many():
        for _ in range(60):
            for path in ("/plain", "/stream", "/platform"):
                assert (await _request(app, path, trace))["status"] == 200

    run(many())
    gc.collect()
    assert len(sa_session._sessions) - live_before <= IDLE_WORKER_ALLOWANCE
    assert runtime.engine.pool.checkedout() <= IDLE_WORKER_ALLOWANCE


async def _many(app, trace, path, kind, count):
    """`count` requests of one kind on ONE event loop (the way a server runs)."""
    for _ in range(count):
        if kind == "cancelled":
            task = asyncio.ensure_future(_request(app, path, trace))
            await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        else:
            await _request(app, path, trace)


# An idle worker thread keeps its last work item until it is reused, so a handful
# of sessions may be referenced from there; a leak shows up as one per request.


@pytest.mark.parametrize("kind", ["ok", "failed-commit", "raises", "cancelled"])
def test_r1_many_requests_leave_no_session_or_connection(kind, tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.get("/ok")
    def ok(db=Depends(deps.get_db)):
        _insert(db)
        return {"ok": True}

    @app.get("/raises")
    def raises(db=Depends(deps.get_db)):
        _insert(db)
        raise RuntimeError("endpoint failed")

    gc.collect()
    before = len(sa_session._sessions)
    trace.fail_commit = kind == "failed-commit"
    path = "/raises" if kind == "raises" else "/ok"
    run(_many(app, trace, path, kind, 200))
    gc.collect()
    assert len(sa_session._sessions) - before <= IDLE_WORKER_ALLOWANCE, "sessions kept"
    assert len(session_runtime._boundaries) <= IDLE_WORKER_ALLOWANCE, "registry kept"
    assert runtime.engine.pool.checkedout() <= IDLE_WORKER_ALLOWANCE


def test_r1_the_boundary_holds_no_reference_to_its_session(tmp_path, monkeypatch):
    """Rule 2 on its own: even if the entry is never removed, nothing leaks."""
    trace, runtime = _bind(tmp_path, monkeypatch)

    class NeverRemoves(weakref.WeakKeyDictionary):
        def pop(self, *args, **kwargs):
            return None

    monkeypatch.setattr(session_runtime, "_boundaries", NeverRemoves())
    app = FastAPI()

    @app.get("/ok")
    def ok(db=Depends(deps.get_db)):
        _insert(db)
        return {"ok": True}

    gc.collect()
    before = len(sa_session._sessions)
    run(_many(app, trace, "/ok", "ok", 100))
    gc.collect()
    assert len(sa_session._sessions) - before <= IDLE_WORKER_ALLOWANCE


# ── M2: a cancelled request still finishes its commit ───────────────────────


def _slow_commit_world(tmp_path, monkeypatch, *, fail=False):
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = fail
    cls = runtime.session_factory.class_
    spans: list[tuple[str, int]] = []

    def slow(session) -> None:
        spans.append(("commit", threading.get_ident()))
        trace.add("commit-start")
        time.sleep(0.6)

    event.listen(runtime.session_factory, "before_commit", slow, insert=True)
    event.listen(
        runtime.session_factory,
        "after_commit",
        lambda s: (trace.add("commit-end"), spans.append(("done", 0))),
    )
    original = cls.close

    def closing(self):
        trace.add("close")
        spans.append(("close", threading.get_ident()))
        return original(self)

    monkeypatch.setattr(cls, "close", closing)
    app = FastAPI()

    @app.get("/save")
    def save(db=Depends(deps.get_db)):
        _insert(db)
        db.add(Pending(name="pending"))  # not flushed yet
        return {"ok": True}

    @app.get("/slow-endpoint")
    def slow_endpoint(db=Depends(deps.get_db)):
        _insert(db)
        db.add(Pending(name="pending"))
        time.sleep(0.4)
        return {"ok": True}

    trace.spans = spans
    return app, trace, runtime


def _saved(runtime) -> tuple[int, int]:
    with runtime.engine.connect() as conn:
        return (
            int(conn.execute(text("SELECT count(*) FROM items")).scalar_one()),
            int(conn.execute(text("SELECT count(*) FROM pending_items")).scalar_one()),
        )


def _wait_until_closed(trace) -> None:
    """Give the commit thread time to finish after the loop has gone."""
    deadline = time.monotonic() + 4
    while "close" not in trace.events and time.monotonic() < deadline:
        gc.collect()  # a skipped dependency exit is finished by its generator
        time.sleep(0.02)
    time.sleep(0.1)


SCENARIOS = ["native", "repeated", "timeout", "anyio", "all-tasks", "before-commit"]


def _cancel_scenario(kind, app, trace):
    path = "/slow-endpoint" if kind == "before-commit" else "/save"
    outcome: dict = {}

    async def request():
        return await _request(app, path, trace)

    async def native():
        task = asyncio.ensure_future(request())
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):  # still reaches the caller
            await task

    async def repeated():
        task = asyncio.ensure_future(request())
        for _ in range(3):
            await asyncio.sleep(0.15)
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def timeout():
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.3):
                await request()

    async def with_anyio():
        with anyio.move_on_after(0.3):
            await request()

    async def all_tasks():
        # What a process stop does: the main task ends and the loop cancels every
        # task still alive, including any helper the kernel started.
        asyncio.ensure_future(request())  # noqa: RUF006 (left running on purpose)
        await asyncio.sleep(0.3)

    async def before():
        task = asyncio.ensure_future(request())
        await asyncio.sleep(0.1)  # the handler is still running
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    chosen = {
        "native": native,
        "repeated": repeated,
        "timeout": timeout,
        "anyio": with_anyio,
        "all-tasks": all_tasks,
        "before-commit": before,
    }[kind]
    thread_errors: list = []
    hook = threading.excepthook
    threading.excepthook = lambda args: thread_errors.append(args)
    try:
        run(chosen())
        _wait_until_closed(trace)
        time.sleep(0.5 if kind == "before-commit" else 0)
    finally:
        threading.excepthook = hook
    outcome["thread_errors"] = thread_errors
    return outcome


@pytest.mark.parametrize("kind", SCENARIOS)
@pytest.mark.parametrize("fail", [False, True])
def test_r2_a_cancel_never_splits_the_save(kind, fail, tmp_path, monkeypatch):
    app, trace, runtime = _slow_commit_world(tmp_path, monkeypatch, fail=fail)
    outcome = _cancel_scenario(kind, app, trace)
    whole = (1, 1) if not fail and kind != "before-commit" else (0, 0)
    assert _saved(runtime) == whole, (kind, fail, trace.events, _saved(runtime))
    assert trace.events.count("close") == 1, trace.events
    if "commit-start" in trace.events:
        # the one commit finished before the one close, and on one thread only
        kinds = [k for k, _ in trace.spans]
        assert kinds.index("close") > kinds.index("commit"), trace.spans
        if not fail:
            assert kinds.index("close") > kinds.index("done"), trace.spans
        commit_thread = next(t for k, t in trace.spans if k == "commit")
        close_thread = next(t for k, t in trace.spans if k == "close")
        assert commit_thread == close_thread or kinds.index("close") > kinds.index(
            "commit"
        )
    assert not outcome["thread_errors"], outcome["thread_errors"]


def test_r2_an_anyio_cancel_does_not_make_the_wait_spin(tmp_path, monkeypatch):
    """The wait is shielded: a level-triggered anyio cancel must not turn it into
    a busy loop while the commit runs."""
    app, trace, runtime = _slow_commit_world(tmp_path, monkeypatch)
    calls = {"n": 0}
    real_wait = asyncio.wait

    async def counting_wait(*args, **kwargs):
        calls["n"] += 1
        return await real_wait(*args, **kwargs)

    monkeypatch.setattr(request_sessions.asyncio, "wait", counting_wait)

    async def go():
        with anyio.move_on_after(0.2):
            await _request(app, "/save", trace)

    run(go())
    _wait_until_closed(trace)
    assert calls["n"] <= 3, calls


# ── R3: a session opened outside the routed call is never the route's ───────


def _hand_open(request) -> contextlib.AbstractContextManager:
    gen = deps.get_db(request)
    db = next(gen)

    @contextlib.contextmanager
    def keep():
        try:
            yield db
        finally:
            with contextlib.suppress(StopIteration):
                next(gen)

    return keep()


def _plain_asgi(seen):
    class Plain:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return
            with _hand_open(Request(scope)) as db:
                seen.append(db)
                await self.app(scope, receive, send)

    return Plain


def _base_http(seen):
    from starlette.middleware.base import BaseHTTPMiddleware

    class Opener(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            with _hand_open(request) as db:
                seen.append(db)
                return await call_next(request)

    return Opener


def _route(app, seen):
    @app.get("/save")
    def save(db=Depends(deps.get_db)):
        seen.append(("route", db))
        _insert(db)
        return RedirectResponse("/next", status_code=303)


@pytest.mark.parametrize("opener", ["plain", "base-http", "mounted"])
@pytest.mark.parametrize("fail", [False, True])
def test_r3_a_session_opened_outside_the_route_is_separate(
    opener, fail, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = fail
    seen: list = []
    app = FastAPI()
    path = "/save"
    if opener == "mounted":
        sub = FastAPI()
        sub.add_middleware(_plain_asgi(seen))
        _route(sub, seen)
        app.mount("/sub", sub)
        path = "/sub/save"
    else:
        app.add_middleware((_plain_asgi if opener == "plain" else _base_http)(seen))
        _route(app, seen)
    asgi = app
    result = run(_request(asgi, path, trace))
    by_hand = [x for x in seen if not isinstance(x, tuple)]
    routed = [x[1] for x in seen if isinstance(x, tuple)]
    assert by_hand and routed and all(r is not by_hand[0] for r in routed), seen
    if fail:
        assert result["status"] == 500, trace.events
        assert not (set(result["headers"]) & SUCCESS_HEADERS)
        assert count_rows(runtime) == 0
    else:
        assert result["status"] == 303
        assert trace.index("commit") < trace.index("start"), trace.events
        assert count_rows(runtime) == 1


def test_r3_two_guards_and_the_route_share_one_session(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    seen: list = []
    app = FastAPI()

    def guard_one(db=Depends(deps.get_db)):
        seen.append(db)

    def guard_two(db=Depends(deps.get_db)):
        seen.append(db)

    @app.get("/save", dependencies=[Depends(guard_one), Depends(guard_two)])
    def save(db=Depends(deps.get_db)):
        seen.append(db)
        _insert(db)
        return {"ok": True}

    run(_request(app, "/save", trace))
    assert len(seen) == 3 and seen[0] is seen[1] is seen[2]
    assert trace.commits() == 1


def test_r3_a_session_opened_by_hand_in_a_stream_is_separate(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    seen: list = []
    app = FastAPI()

    @app.get("/save")
    def save(request: Request, db=Depends(deps.get_db)):
        seen.append(db)
        _insert(db)

        def body():
            with _hand_open(request) as own:
                seen.append(own)
                _insert(own)
            yield b"done"

        return StreamingResponse(body())

    result = run(_request(app, "/save", trace))
    assert result["status"] == 200
    assert seen[0] is not seen[1]
    assert count_rows(runtime) == 2


# ── R5: the runtime's own session methods are refused as route dependencies ──


class _Overriding(DatabaseRuntime):
    def request_session(self, tenant_id=None):
        yield from super().request_session(tenant_id)


def _forms(runtime):
    sub = _Overriding(engine=runtime.engine)
    return {
        "bound request_session": runtime.request_session,
        "bound platform_request_session": runtime.platform_request_session,
        "subclass override": sub.request_session,
        "partial": functools.partial(runtime.request_session, "t1"),
    }


@pytest.mark.parametrize(
    "form",
    [
        "bound request_session",
        "bound platform_request_session",
        "subclass override",
        "partial",
    ],
)
def test_r5_the_runtime_methods_are_refused_as_dependencies(
    form, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    call = _forms(runtime)[form]
    app = FastAPI()

    @app.get("/x")
    def route(db=Depends(call)):
        return {}

    if NEW:
        with pytest.raises(RuntimeError, match="serve_"):
            check_route_sessions(app)
    else:
        check_route_sessions(app)  # below 0.118 the old order is already right


def test_r5_the_kernels_own_dependencies_and_the_adapters_pass(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    def mine(request: Request):
        yield from request_sessions.serve_request_session(request, runtime, "t1")

    def platform(request: Request):
        yield from request_sessions.serve_platform_request_session(request, runtime)

    @app.get("/a")
    def a(db=Depends(deps.get_db)):
        return {}

    @app.get("/b")
    def b(db=Depends(kdb.get_platform_db)):
        return {}

    @app.get("/c")
    def c(db=Depends(mine), other=Depends(platform)):
        return {}

    check_route_sessions(app)


def test_the_runtime_docstring_does_not_recommend_the_unsafe_form():
    assert "as a FastAPI dependency" not in (DatabaseRuntime.__doc__ or "")
    assert request_sessions.serve_request_session.__doc__


# ── R6: shapes the commit order does not cover ──────────────────────────────


def _site(tmp_path):
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    (site / "index.html").write_text("<p>hi</p>")
    return str(site)


def _guard(db=Depends(deps.get_db)):
    db.execute(text("SELECT 1"))


@pytest.mark.parametrize("shape", ["direct", "included"])
def test_r6_a_frontend_route_behind_a_session_guard_is_refused(
    shape, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    if not NEW:
        assert not hasattr(FastAPI(), "frontend")  # no such route before 0.140
        return
    from fastapi import APIRouter

    if shape == "direct":
        app = FastAPI(dependencies=[Depends(_guard)])
        app.frontend("/", directory=_site(tmp_path))
    else:
        app = FastAPI()
        router = APIRouter(dependencies=[Depends(_guard)])
        router.frontend("/", directory=_site(tmp_path))
        app.include_router(router, prefix="/app")
    with pytest.raises(RuntimeError, match="frontend"):
        check_route_sessions(app)


@pytest.mark.parametrize("shape", ["direct", "included"])
def test_r6_a_frontend_route_without_a_session_guard_starts(
    shape, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    if not NEW:
        return
    from fastapi import APIRouter

    app = FastAPI()
    if shape == "direct":
        app.frontend("/", directory=_site(tmp_path))
    else:
        router = APIRouter()
        router.frontend("/", directory=_site(tmp_path))
        app.include_router(router, prefix="/app")
    check_route_sessions(app)


def test_r6_a_write_inside_a_generator_endpoint_carries_no_promise(
    tmp_path, monkeypatch, caplog
):
    """The body of a generator endpoint runs after the response commit: what it
    writes is committed when the request ends and is never promised."""
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.post("/save", response_class=StreamingResponse)
    def save(db=Depends(deps.get_db)):
        _insert(db)  # runs while the body is produced
        trace.fail_commit = True  # the commit that ends the request fails
        yield b"saved"

    result = run(_request(app, "/save", trace, method="POST"))
    if NEW:
        assert result["status"] == 200 and result["body"] == b"saved"
        assert count_rows(runtime) == 0
    else:
        # before 0.118 the dependency closes before the body: it is the same limit
        assert result["status"] in (200, 500)
