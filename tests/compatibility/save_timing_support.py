"""Shared helpers for the request-save-timing tests.

Not collected as tests. A plain test client cannot show ORDER, so these helpers
drive the app with raw ASGI messages and record the response start and every
commit in ONE ordered list.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

from dotmac_kernel.session_runtime import DatabaseRuntime
from sqlalchemy import create_engine, event, text

SUCCESS_HEADERS = frozenset({"set-cookie", "location", "hx-redirect"})


class Boom(Exception):
    """The injected commit failure."""


class Trace:
    """One ordered list of events plus the switch that makes a commit fail."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.fail_commit = False
        self.session_ids: list[int] = []
        self._lock = threading.Lock()

    def add(self, item: str) -> None:
        with self._lock:
            self.events.append(item)

    def commits(self) -> int:
        return sum(1 for e in self.events if e == "commit")

    def index(self, prefix: str) -> int:
        for position, item in enumerate(self.events):
            if item.startswith(prefix):
                return position
        raise AssertionError(f"{prefix!r} not in {self.events}")


def sqlite_runtime(path: str, trace: Trace) -> DatabaseRuntime:
    """A real `DatabaseRuntime` over a file SQLite database (no tenant)."""
    engine = create_engine(f"sqlite:///{path}", future=True)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS items (name TEXT)"))
    runtime = DatabaseRuntime(engine=engine)

    def before_commit(session: Any) -> None:
        trace.add("commit")
        with trace._lock:
            trace.session_ids.append(id(session))
        if trace.fail_commit:
            raise Boom("injected commit failure")

    for factory in (runtime.session_factory, runtime.platform_session_factory):
        event.listen(factory, "before_commit", before_commit)
    return runtime


def count_rows(runtime: DatabaseRuntime) -> int:
    with runtime.engine.connect() as conn:
        return int(conn.execute(text("SELECT count(*) FROM items")).scalar_one())


async def asgi_request(
    app: Any,
    path: str,
    trace: Trace,
    *,
    method: str = "GET",
    headers: list[tuple[bytes, bytes]] | None = None,
    after_start: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Send one request as raw ASGI. Returns the response start and the body.

    The start is appended to `trace` so it orders against commits.
    """
    sent: list[dict[str, Any]] = []
    raised: list[BaseException] = []

    gone = asyncio.Event()  # never set: a real client stays connected
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            await asyncio.sleep(0)
            return {"type": "http.request", "body": b"", "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)
        if message["type"] == "http.response.start":
            names = sorted(
                {k.decode().lower() for k, _ in message["headers"]} & SUCCESS_HEADERS
            )
            trace.add(f"start {message['status']} {','.join(names)}".strip())
            if after_start is not None:
                after_start()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers or [],
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("192.0.2.10", 1),
        "root_path": "",
    }
    try:
        await app(scope, receive, send)
    except asyncio.CancelledError:
        raise
    except BaseException as exc:  # a 500 is re-raised to the server by Starlette
        raised.append(exc)
    starts = [m for m in sent if m["type"] == "http.response.start"]
    body = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return {
        "starts": starts,
        "status": starts[0]["status"] if starts else None,
        "headers": {k.decode().lower(): v.decode() for k, v in starts[0]["headers"]}
        if starts
        else {},
        "body": body,
        "raised": raised,
    }


def run(coro: Any) -> Any:
    return asyncio.run(coro)
