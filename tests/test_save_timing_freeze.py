"""F1: a request waiting on a row must not stop the server (real process).

Request 1 updates a row and keeps working until just before its commit.
Request 2, a form handler, needs the same row. `/health` must keep answering
and both requests must finish. A control variant that blocks the event loop must
make `/health` time out, which shows the check can detect a stalled loop.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from tests.compatibility.save_timing_pg import (
    _pg_world_fixture,  # noqa: F401 (registers the `pg_world` fixture)
)

ROOT = Path(__file__).resolve().parents[1]
HEALTH_TIMEOUT = 3.0


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(pg_world, request):
    port = _free_port()
    env = dict(os.environ)
    env.update(
        SAVE_TIMING_APP_URL=pg_world.app_url,
        SAVE_TIMING_SCHEMA=pg_world.schema,
    )
    mutate = getattr(request, "param", None)
    if mutate:
        env["SAVE_TIMING_MUTATE"] = mutate
    process = subprocess.Popen(  # noqa: S603 (fixed argv, own interpreter)
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.compatibility.save_timing_server_app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=open(os.environ.get("SAVE_TIMING_SERVER_LOG", os.devnull), "w"),
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if process.poll() is not None:
                pytest.fail("test server exited during start")
            try:
                if (
                    httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code
                    == 200
                ):
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        else:
            pytest.fail("test server did not start")
        yield port
    finally:
        process.kill()  # a frozen server cannot handle SIGTERM
        process.wait(10)


async def _health(port: int) -> int | str:
    try:
        async with httpx.AsyncClient(timeout=HEALTH_TIMEOUT) as client:
            return (await client.get(f"http://127.0.0.1:{port}/health")).status_code
    except httpx.HTTPError as exc:
        return f"no answer within {HEALTH_TIMEOUT}s ({type(exc).__name__})"


def _hot(pg_world) -> int:
    with pg_world.admin_engine.connect() as c:
        query = text(f"SELECT n FROM {pg_world.schema}.hot")  # noqa: S608
        return int(c.execute(query).scalar_one())


async def _scenario(port: int, second: str) -> tuple[int | str, int | str, int | str]:
    base = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient(base_url=base, timeout=30) as client:
        first = asyncio.create_task(client.post("/one"))
        await asyncio.sleep(0.5)  # request 1 holds the row and is still working
        other = asyncio.create_task(client.post(second))
        await asyncio.sleep(0.4)
        health = await _health(port)
        results = []
        for task in (first, other):
            try:
                results.append((await task).status_code)
            except httpx.HTTPError as exc:
                results.append(type(exc).__name__)
        return health, results[0], results[1]


def test_f1_form_handler_waiting_on_a_row_does_not_freeze_the_server(
    server,
    pg_world,
):
    before = _hot(pg_world)
    health, one, two = asyncio.run(_scenario(server, "/two_def"))
    assert health == 200, health
    assert (one, two) == (200, 200)
    assert _hot(pg_world) == before + 2


def test_f1_blocking_async_handler_does_freeze_the_server(server, pg_world):
    """Negative control: the test must be able to see the fault."""
    health, _one, _two = asyncio.run(_scenario(server, "/two_async"))
    # A timeout specifically: any other failure would not show a stalled loop.
    assert isinstance(health, str) and "Timeout" in health, health


WAITERS = 45  # more than the 40 shared worker threads


async def _holder_with_every_thread_blocked(port: int, pg_world) -> tuple[bool, int]:
    """Request 1 holds the row lock and then commits; 45 form handlers wait on
    that lock and take every shared worker thread. Returns whether request 1 was
    answered and its change visible 3.5 s in (the waiters time out only at 8 s)."""
    base = f"http://127.0.0.1:{port}"
    limits = httpx.Limits(max_connections=WAITERS + 5)
    async with httpx.AsyncClient(base_url=base, timeout=30, limits=limits) as client:
        before = _hot(pg_world)
        first = asyncio.create_task(client.post("/one_async"))
        await asyncio.sleep(0.4)  # request 1 holds the row lock
        waiters = [asyncio.create_task(client.post("/two_def")) for _ in range(WAITERS)]
        await asyncio.sleep(3.5)
        answered = first.done() and not first.cancelled() and first.exception() is None
        saved = _hot(pg_world) - before
        await asyncio.gather(first, *waiters, return_exceptions=True)
        return answered, saved


def test_f3_commit_works_when_every_shared_worker_thread_is_blocked(server, pg_world):
    """The request holding the lock still commits, because the commit does not
    wait for a shared worker thread. (The waiters themselves starve for threads
    until their own lock timeout; that is not what is under test.)"""
    answered, saved = asyncio.run(_holder_with_every_thread_blocked(server, pg_world))
    assert answered, "request 1 was not answered while every worker thread was blocked"
    assert saved >= 1, "request 1's change was not committed in time"


@pytest.mark.parametrize("server", ["shared_limiter"], indirect=True)
def test_f3_mutation_the_shared_limiter_is_caught(server, pg_world):
    """With the commit on the shared threads the same scenario must fail. On
    FastAPI 0.115 dependency exit already has its own limiter, so nothing
    changes there and it still passes."""
    import fastapi

    answered, saved = asyncio.run(_holder_with_every_thread_blocked(server, pg_world))
    if fastapi.__version__.startswith("0.115"):
        assert answered and saved >= 1
        return
    assert not (answered and saved >= 1), "the mutation was not detected"
