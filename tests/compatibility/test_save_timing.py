"""Kernel request sessions commit before the response starts.

Every case runs on the two supported FastAPI lines (0.115.x and 0.140.x); the
first assertion pins which one is installed. Order is recorded from raw ASGI
messages (see `save_timing_support`).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace

import fastapi
import pytest
from dotmac_kernel import db as kdb
from dotmac_kernel import deps
from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.testclient import TestClient
from sqlalchemy import Integer, String, event, select, text
from sqlalchemy.orm import declarative_base, mapped_column

from tests.compatibility.save_timing_support import (
    SUCCESS_HEADERS,
    Boom,
    Trace,
    count_rows,
    run,
    sqlite_runtime,
)
from tests.compatibility.save_timing_support import asgi_request as _request

SUPPORTED = ("0.115.14", "0.140.13")


def test_installed_fastapi_is_a_tested_version() -> None:
    assert fastapi.__version__ in SUPPORTED


def _answer(kind: str):
    if kind == "json":
        return {"saved": True}
    if kind == "page":
        return HTMLResponse("saved", headers={"set-cookie": "a=b"})
    if kind == "redirect":
        return RedirectResponse("/next", status_code=303)
    return HTMLResponse("", headers={"HX-Redirect": "/next"})


KINDS = ("json", "page", "redirect", "hx")


@pytest.fixture
def world(tmp_path, monkeypatch):
    trace = Trace()
    runtime = sqlite_runtime(str(tmp_path / "t.db"), trace)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(kdb, "runtime", runtime, raising=False)
    app = FastAPI()

    for kind in KINDS:

        def sync_route(db=Depends(deps.get_db), _k=kind):
            db.execute(text("INSERT INTO items VALUES ('x')"))
            trace.add("endpoint")
            return _answer(_k)

        async def async_route(db=Depends(deps.get_db), _k=kind):
            db.execute(text("INSERT INTO items VALUES ('x')"))
            trace.add("endpoint")
            return _answer(_k)

        app.get(f"/sync/{kind}")(sync_route)
        app.get(f"/async/{kind}")(async_route)
    return app, trace, runtime


CASES = [f"{flavour}/{kind}" for flavour in ("sync", "async") for kind in KINDS]


@pytest.mark.parametrize("case", CASES)
def test_s1_failing_commit_gives_an_error_and_no_success_signal(case, world):
    app, trace, runtime = world
    trace.fail_commit = True
    result = run(_request(app, f"/{case}", trace))
    assert len(result["starts"]) == 1, trace.events
    assert result["status"] == 500, trace.events
    assert not (set(result["headers"]) & SUCCESS_HEADERS), result["headers"]
    assert count_rows(runtime) == 0


@pytest.mark.parametrize("case", CASES)
def test_s2_successful_commit_precedes_the_response_start(case, world):
    app, trace, runtime = world
    result = run(_request(app, f"/{case}", trace))
    assert result["status"] in (200, 303), trace.events
    assert trace.index("commit") < trace.index("start"), trace.events
    assert trace.commits() == 1
    assert count_rows(runtime) == 1


def test_o1_platform_route_and_guard_share_one_session(tmp_path, monkeypatch):
    """A route on `db.get_platform_db` and a guard on `deps.get_platform_db`
    are two different functions; they must still get ONE session."""
    trace = Trace()
    runtime = sqlite_runtime(str(tmp_path / "t.db"), trace)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(kdb, "runtime", runtime, raising=False)
    seen: dict[str, object] = {}

    def guard(db=Depends(deps.get_platform_db)):
        seen["guard"] = db
        db.execute(text("SELECT 1"))

    app = FastAPI()

    @app.get("/p", dependencies=[Depends(guard)])
    def route(db=Depends(kdb.get_platform_db)):
        seen["route"] = db
        db.execute(text("INSERT INTO items VALUES ('x')"))
        return {"ok": True}

    result = run(_request(app, "/p", trace))
    assert result["status"] == 200
    assert seen["guard"] is seen["route"]
    assert trace.commits() == 1
    assert len(set(trace.session_ids)) == 1


# ── more save-timing cases ──────────────────────────────────────────────────


NEW_STACK = fastapi.__version__.startswith("0.140")  # inner stack exists

OrmBase = declarative_base()


class OrmItem(OrmBase):
    __tablename__ = "orm_items"
    id = mapped_column(Integer, primary_key=True)
    name = mapped_column(String)


def _bind(tmp_path, monkeypatch):
    trace = Trace()
    runtime = sqlite_runtime(str(tmp_path / "t.db"), trace)
    OrmBase.metadata.create_all(runtime.engine)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(kdb, "runtime", runtime, raising=False)
    return trace, runtime


def _insert(db) -> None:
    db.execute(text("INSERT INTO items VALUES ('x')"))


def test_s3_a_redirected_get_sees_the_save(tmp_path, monkeypatch):
    """The browser follows the 303 at once; the commit is slow (300 ms)."""
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    def slow(_session) -> None:
        time.sleep(0.3)

    event.listen(runtime.session_factory, "before_commit", slow)

    @app.post("/save")
    def save(db=Depends(deps.get_db)):
        _insert(db)
        return RedirectResponse("/count", status_code=303)

    @app.get("/count")
    def count(db=Depends(deps.get_db)):
        return {"n": db.execute(text("SELECT count(*) FROM items")).scalar_one()}

    followed: list[dict] = []

    def follow() -> None:
        followed.append(run(_request(app, "/count", Trace())))

    threads: list[threading.Thread] = []

    def after_start() -> None:  # the client reads the 303 and follows it
        thread = threading.Thread(target=follow)
        thread.start()
        threads.append(thread)

    result = run(_request(app, "/save", trace, method="POST", after_start=after_start))
    for thread in threads:
        thread.join()
    assert result["status"] == 303
    assert b'"n":1' in followed[0]["body"], followed[0]["body"]


def _swallow_app(trace, order: str):
    app = FastAPI()

    def swallow():
        try:
            yield
        except Exception:
            trace.add("swallowed")

    if order == "after_session":

        @app.get("/r")
        def route(db=Depends(deps.get_db), _w=Depends(swallow)):
            _insert(db)
            return {"ok": True}

        @app.get("/boom")
        def boom(db=Depends(deps.get_db), _w=Depends(swallow)):
            _insert(db)
            raise ValueError("endpoint failed")

    else:

        @app.get("/r")
        def route2(_w=Depends(swallow), db=Depends(deps.get_db)):
            _insert(db)
            return {"ok": True}

        @app.get("/boom")
        def boom2(_w=Depends(swallow), db=Depends(deps.get_db)):
            _insert(db)
            raise ValueError("endpoint failed")

    return app


@pytest.mark.parametrize("order", ["after_session", "before_session"])
def test_s4_failed_commit_hidden_by_another_dependency_still_errors(
    order, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = True
    result = run(_request(_swallow_app(trace, order), "/r", trace))
    if not NEW_STACK and order == "before_session":
        # Known limit on FastAPI 0.115: a dependency entered BEFORE the session
        # that swallows every exception hides the failed commit. 0.121+ answers 500.
        assert result["status"] == 200 and count_rows(runtime) == 0, trace.events
        return
    assert result["status"] == 500, trace.events
    assert not (set(result["headers"]) & SUCCESS_HEADERS)
    assert trace.commits() == 1, trace.events
    assert count_rows(runtime) == 0


@pytest.mark.parametrize("order", ["after_session", "before_session"])
def test_s5_endpoint_error_hidden_by_another_dependency_saves_nothing(
    order, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    run(_request(_swallow_app(trace, order), "/boom", trace))
    if not NEW_STACK and order == "after_session":
        # Known limit on FastAPI 0.115: the session never hears of an error that
        # a dependency entered after it swallowed. 0.121+ saves nothing.
        assert trace.commits() == 1
        return
    assert trace.commits() == 0, trace.events
    assert count_rows(runtime) == 0


class NeedsLogin(Exception):
    pass


def test_s6_http_error_and_login_redirect_do_not_commit(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.exception_handler(NeedsLogin)
    def _login(_request, _exc):
        return RedirectResponse("/login", status_code=303)

    @app.get("/forbidden")
    def forbidden(db=Depends(deps.get_db)):
        _insert(db)
        raise HTTPException(403)

    @app.get("/gate")
    def gate(db=Depends(deps.get_db)):
        _insert(db)
        raise NeedsLogin

    assert run(_request(app, "/forbidden", trace))["status"] == 403
    assert run(_request(app, "/gate", trace))["status"] == 303
    assert trace.commits() == 0, trace.events
    assert count_rows(runtime) == 0


def test_s7_a_returned_400_response_keeps_the_commit(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.get("/refuse")
    def refuse(db=Depends(deps.get_db)):
        _insert(db)  # a recorded refusal
        return JSONResponse({"error": "no"}, status_code=400)

    assert run(_request(app, "/refuse", trace))["status"] == 400
    assert trace.commits() == 1
    assert count_rows(runtime) == 1


def test_s8_s9_background_tasks_run_after_the_commit_and_cannot_undo_it(
    tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()
    seen: list[int] = []

    def reader() -> None:
        with runtime.session_factory() as other:
            seen.append(other.execute(text("SELECT count(*) FROM items")).scalar_one())

    def failing() -> None:
        raise Boom("task failed")

    @app.get("/task")
    def task(background: BackgroundTasks, db=Depends(deps.get_db)):
        _insert(db)
        background.add_task(reader)
        return {"ok": True}

    @app.get("/failing")
    def failing_route(background: BackgroundTasks, db=Depends(deps.get_db)):
        _insert(db)
        background.add_task(failing)
        return {"ok": True}

    run(_request(app, "/task", trace))
    assert seen == [1], "S8: the task must see the saved row"
    result = run(_request(app, "/failing", trace))
    assert result["status"] == 200
    assert count_rows(runtime) == 2, "S9: a failing task must not undo the save"


def test_s10_stream_commit_precedes_the_first_byte(tmp_path, monkeypatch, caplog):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()
    seen: list[object] = []

    @app.get("/stream")
    def stream(db=Depends(deps.get_db)):
        _insert(db)

        def chunks() -> Iterator[bytes]:
            trace.add("generator")
            if NEW_STACK:
                seen.append(db.execute(text("SELECT count(*) FROM items")).scalar_one())
                db.add(OrmItem(name="late"))
            yield b"data"

        return StreamingResponse(chunks())

    with caplog.at_level(logging.WARNING):
        result = run(_request(app, "/stream", trace))
    assert result["body"] == b"data"
    assert trace.index("commit") < trace.index("start") < trace.index("generator")
    if NEW_STACK:
        assert seen == [1], "a read through the session inside the stream works"
        assert any(
            "wrote after its response commit" in r.message for r in caplog.records
        )
        with runtime.engine.connect() as conn:
            assert (
                conn.execute(text("SELECT count(*) FROM orm_items")).scalar_one() == 1
            )


def test_s11_file_response_and_head_commit_first(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    payload = tmp_path / "file.txt"
    payload.write_text("hello")
    app = FastAPI()

    @app.get("/file")
    def file(db=Depends(deps.get_db)):
        _insert(db)
        return FileResponse(str(payload))

    @app.api_route("/both", methods=["GET", "HEAD"])
    def both(db=Depends(deps.get_db)):
        _insert(db)
        return {"ok": True}

    for path, method in (("/file", "GET"), ("/both", "HEAD")):
        trace.events.clear()
        result = run(_request(app, path, trace, method=method))
        assert result["status"] == 200, (path, trace.events)
        assert trace.index("commit") < trace.index("start"), (path, trace.events)


def test_s12_a_handler_that_commits_and_writes_again_saves_both(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.get("/twice")
    def twice(db=Depends(deps.get_db)):
        _insert(db)
        db.commit()
        _insert(db)
        return {"ok": True}

    assert run(_request(app, "/twice", trace))["status"] == 200
    assert trace.commits() == 2  # the handler's own, then the one for the response
    assert count_rows(runtime) == 2
    assert trace.index("commit") < trace.index("start")


def test_s13_middleware_reads_a_loaded_value_after_the_response(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    with runtime.session_factory() as seed:
        seed.add(OrmItem(name="actor"))
        seed.commit()
    queries: list[str] = []
    event.listen(
        runtime.engine,
        "before_cursor_execute",
        lambda *a: queries.append(a[2]),
    )
    app = FastAPI()
    read: list[str] = []

    @app.get("/who")
    def who(request: Request, db=Depends(deps.get_db)):
        request.state.actor = db.scalars(select(OrmItem)).first()
        return {"ok": True}

    def middleware(inner):
        async def call(scope, receive, send):
            await inner(scope, receive, send)
            queries.clear()
            read.append(scope["state"]["actor"].name)  # after the response

        return call

    run(_request(middleware(app), "/who", trace))
    assert read == ["actor"]
    assert queries == [], f"reading a loaded value ran a query: {queries}"


def test_s14_websocket_with_the_platform_session_is_unchanged(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, db=Depends(kdb.get_platform_db)):
        await websocket.accept()
        _insert(db)
        await websocket.send_text("hi")
        await websocket.close()

    with TestClient(app).websocket_connect("/ws") as sock:
        assert sock.receive_text() == "hi"
    assert count_rows(runtime) == 1
    assert trace.commits() == 1


def test_s15_dependency_overrides_are_keyed_by_function(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    marker = object()
    app = FastAPI()
    got: dict[str, object] = {}

    @app.get("/tenant_pair")
    def a(db=Depends(deps.get_db)):
        got["deps"] = db
        return {}

    @app.get("/other_pair")
    def b(db=Depends(kdb.get_db)):
        got["kdb"] = db
        return {}

    app.dependency_overrides[deps.get_db] = lambda: marker  # plain function
    run(_request(app, "/tenant_pair", trace))
    run(_request(app, "/other_pair", trace))
    assert got["deps"] is marker
    assert got["kdb"] is not marker  # overriding one of the pair leaves the other

    def generator_override():
        yield marker

    app.dependency_overrides[deps.get_db] = generator_override
    got.clear()
    run(_request(app, "/tenant_pair", trace))
    assert got["deps"] is marker


# ── one session per request ─────────────────────────────────────────────────


def test_o2_o6_both_import_paths_and_a_fresh_cache_share_one_session(
    tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()
    seen: dict[str, object] = {}

    def guard(db=Depends(deps.get_db)):  # how kernel guards ask for it
        seen["guard"] = db

    def fresh(db=Depends(deps.get_db, use_cache=False)):
        seen["fresh"] = db

    @app.get("/x", dependencies=[Depends(guard), Depends(fresh)])
    def route(db=Depends(kdb.get_db)):
        seen["route"] = db
        _insert(db)
        return {}

    assert run(_request(app, "/x", trace))["status"] == 200
    assert seen["guard"] is seen["route"] is seen["fresh"]
    assert trace.commits() == 1 and len(set(trace.session_ids)) == 1


def test_o3_concurrent_requests_never_share_a_session(tmp_path, monkeypatch):
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()
    sessions: list[object] = []

    @app.get("/slow")
    async def slow(db=Depends(deps.get_db)):
        sessions.append(db)
        await asyncio.sleep(0.05)
        return {}

    async def both():
        return await asyncio.gather(
            _request(app, "/slow", trace), _request(app, "/slow", trace)
        )

    run(both())
    assert len(sessions) == 2 and sessions[0] is not sessions[1]


class _FakeRuntime:
    """Records which tenant each session was opened for (no database)."""

    def __init__(self) -> None:
        self.opened: list[object] = []

    def request_session(self, tenant_id):
        session = SimpleNamespace(tenant=tenant_id)
        self.opened.append(session)
        yield session

    def platform_request_session(self):
        session = SimpleNamespace(tenant="platform")
        self.opened.append(session)
        yield session


def test_o4_a_changed_tenant_id_opens_a_new_session(monkeypatch):
    fake = _FakeRuntime()
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: fake)
    app = FastAPI()
    seen: dict[str, object] = {}

    def first(db=Depends(deps.get_db)):
        seen["first"] = db

    def switch(request: Request):
        request.state.tenant = SimpleNamespace(id="tenant-two")

    def second(db=Depends(deps.get_db, use_cache=False)):
        seen["second"] = db

    @app.middleware("http")
    async def tenant(request, call_next):
        request.state.tenant = SimpleNamespace(id="tenant-one")
        return await call_next(request)

    @app.get("/t", dependencies=[Depends(first), Depends(switch), Depends(second)])
    def route():
        return {}

    assert TestClient(app).get("/t").status_code == 200
    assert seen["first"].tenant == "tenant-one"
    assert seen["second"].tenant == "tenant-two"
    assert seen["first"] is not seen["second"]


# ── discarded responses (S16) ───────────────────────────────────────────────


class _Resource:
    """Something opened before the response is returned: a network client."""

    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def _stream_app(trace, resources):
    app = FastAPI()

    async def owner():
        resource = _Resource()
        resources.append(resource)
        try:
            yield resource
        finally:
            resource.close()

    @app.get("/stream")
    def stream(
        background: BackgroundTasks,
        db=Depends(deps.get_db),
        resource=Depends(owner),
    ):
        _insert(db)
        background.add_task(lambda: trace.add("background"))

        async def chunks():
            trace.add(f"generator closed={resource.closed}")
            yield b"data"

        return StreamingResponse(chunks())

    @app.get("/unowned")
    def unowned(background: BackgroundTasks, db=Depends(deps.get_db)):
        _insert(db)
        resource = _Resource()
        resources.append(resource)

        def chunks():
            try:
                yield b"data"
            finally:  # never runs when the response is discarded
                resource.close()

        return StreamingResponse(chunks())

    return app


def test_s16_a_discarded_stream_is_never_read_and_the_owner_closes_the_resource(
    tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = True
    resources: list[_Resource] = []
    result = run(_request(_stream_app(trace, resources), "/stream", trace))
    assert result["status"] == 500
    assert not any(e.startswith("generator") for e in trace.events), trace.events
    assert "background" not in trace.events
    assert count_rows(runtime) == 0
    if NEW_STACK:
        assert [r.closed for r in resources] == [1]  # closed once, by its owner


def test_s16_with_a_good_commit_the_owner_closes_after_the_last_byte(
    tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    resources: list[_Resource] = []
    result = run(_request(_stream_app(trace, resources), "/stream", trace))
    assert result["status"] == 200 and result["body"] == b"data"
    assert [r.closed for r in resources] == [1]
    if NEW_STACK:
        # still open while the stream ran; on 0.115 it closes before the stream
        assert "generator closed=0" in trace.events, trace.events
    else:
        assert "generator closed=1" in trace.events, trace.events


def test_s16_a_resource_closed_only_inside_the_stream_leaks_when_discarded(
    tmp_path, monkeypatch
):
    """Why the app must own it in a dependency: the kernel cannot close it."""
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = True
    resources: list[_Resource] = []
    run(_request(_stream_app(trace, resources), "/unowned", trace))
    assert [r.closed for r in resources] == [0]  # leaked: documented limit


# ── a function-scoped app dependency around the session (5b) ───────────────


def test_late_write_by_a_function_scoped_dependency_is_committed_not_lost(
    tmp_path, monkeypatch, caplog
):
    """A dependency entered BEFORE the session on the function stack exits after
    the commit callback. Its write through the request session lands in a new
    transaction that the end of the request commits. It is not lost; the answer
    made no promise about it."""
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()
    holder: dict[str, object] = {}

    def early():
        try:
            yield
        finally:
            db = holder["db"]
            db.execute(text("INSERT INTO items VALUES ('late')"))  # type: ignore[attr-defined]
            trace.add("late write")

    @app.get("/late")
    def late(db=Depends(deps.get_db)):
        holder["db"] = db
        _insert(db)
        return {"ok": True}

    if NEW_STACK:
        # a function-scoped dependency declared before the session
        app = FastAPI()

        @app.get("/late")
        def late_new(_e=Depends(early, scope="function"), db=Depends(deps.get_db)):
            holder["db"] = db
            _insert(db)
            return {"ok": True}

    result = run(_request(app, "/late", trace))
    assert result["status"] == 200
    if NEW_STACK:
        assert trace.index("commit") < trace.index("late write"), trace.events
        assert count_rows(runtime) == 2  # the late row was committed at the end
        assert trace.commits() == 2


def test_late_failure_in_a_function_scoped_dependency_reports_an_error_after_the_save(
    tmp_path, monkeypatch
):
    """The change was committed before the late failure, yet the client gets an
    error: the unavoidable shape of any failure after the commit."""
    if not NEW_STACK:
        assert fastapi.__version__.startswith("0.115")
        return
    trace, runtime = _bind(tmp_path, monkeypatch)
    app = FastAPI()

    def early():
        try:
            yield
        finally:
            raise Boom("late failure")

    @app.get("/late")
    def late(_e=Depends(early, scope="function"), db=Depends(deps.get_db)):
        _insert(db)
        return {"ok": True}

    result = run(_request(app, "/late", trace))
    assert result["status"] == 500
    assert count_rows(runtime) == 1  # saved, and reported as an error


# ── mounted sub-apps and BaseHTTPMiddleware (5d) ───────────────────────────


@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("where", ["middleware", "mounted", "mounted_with_middleware"])
def test_base_http_middleware_and_mounted_sub_apps_keep_the_order(
    where, fail, tmp_path, monkeypatch
):
    trace, runtime = _bind(tmp_path, monkeypatch)
    trace.fail_commit = fail

    def build(prefix: str) -> FastAPI:
        inner = FastAPI()

        @inner.get(f"{prefix}/save")
        def save(db=Depends(deps.get_db)):
            _insert(db)
            return RedirectResponse("/next", status_code=303)

        return inner

    if where == "middleware":
        app = build("")
        path = "/save"
    else:
        app = FastAPI()
        app.mount("/sub", build(""))
        path = "/sub/save"
    if where != "mounted":

        @app.middleware("http")
        async def passthrough(request, call_next):
            return await call_next(request)

    result = run(_request(app, path, trace))
    if fail:
        assert result["status"] == 500, trace.events
        assert not (set(result["headers"]) & SUCCESS_HEADERS)
        assert count_rows(runtime) == 0
    else:
        assert result["status"] == 303
        assert trace.index("commit") < trace.index("start"), trace.events
        assert count_rows(runtime) == 1
    assert trace.commits() == 1


def test_o7_a_strict_binding_serves_the_deps_pair_and_refuses_the_db_pair(tmp_path):
    import os
    import subprocess
    import sys

    script = f"""
import sys
from sqlalchemy import create_engine
from dotmac_kernel.session_runtime import DatabaseRuntime, bind_database_runtime
runtime = DatabaseRuntime(engine=create_engine("sqlite:///{tmp_path / 's.db'}"))
bind_database_runtime(runtime, required=True)
from dotmac_kernel import deps
from types import SimpleNamespace
request = SimpleNamespace(scope={{"type": "x"}}, state=SimpleNamespace(tenant=None))
gen = deps.get_db(request)
session = next(gen)
gen.close()
print("deps-ok", type(session).__name__)
import dotmac_kernel.db as kdb
try:
    kdb.get_db
except Exception as exc:
    print("db-refused", type(exc).__name__)
"""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DATABASE", "PLATFORM_DATABASE"))
    }
    out = subprocess.run(  # noqa: S603 - fixed argv, own interpreter
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env={**env, "PYTHONPATH": os.pathsep.join(sys.path)},
        timeout=60,
        cwd=tmp_path,
    )
    assert "deps-ok Session" in out.stdout, (out.stdout, out.stderr[-500:])
    assert "db-refused" in out.stdout, (out.stdout, out.stderr[-500:])
