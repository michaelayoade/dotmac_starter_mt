"""The event loop must stay free while a request waits on the database.

Run against a REAL uvicorn process: a test client sends one request at a time on
one thread and so cannot show the fault. If an `async def` handler or middleware
does blocking database work, one request waiting on a lock stops the whole
process (`/health` included) until the lock is released, or forever when the
lock holder needs that same process to finish.

Both tests hold a lock from the test process, send requests that need it, and
require `/health` to keep answering meanwhile:
- sign-in: the sign-in handler waits on the person's row lock in a worker thread;
- burst: the tenant lookup runs in a worker thread with its own small limiter.
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.conftest import DEFAULT_TEST_PASSWORD, provision_owner
from tests.start_limit import APPLICATION_START_SECONDS

ROOT = Path(__file__).resolve().parents[1]
HEALTH_TIMEOUT = 3.0


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(admin_session, tenant_a):
    """A uvicorn process on the test database.

    Depending on the data fixtures makes the server tear down FIRST: a frozen
    server holds locks the tenant clean-up would otherwise wait on forever.
    """
    import httpx

    port = _free_port()
    env = dict(os.environ)
    env.update(
        {
            "PLATFORM_ROOT_DOMAIN": "localhost",
            "RATE_LIMIT_ENABLED": "false",
            # Without this the app is production, which wants a proxy named.
            "ENVIRONMENT": "test",
        }
    )
    process = subprocess.Popen(  # noqa: S603 (fixed argv, own interpreter)
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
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
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + APPLICATION_START_SECONDS
        while time.time() < deadline:
            if process.poll() is not None:
                pytest.fail("test server exited during start")
            try:
                ok = httpx.get(
                    f"http://127.0.0.1:{port}/health",
                    headers={"Host": "localhost"},
                    timeout=1,
                ).status_code
                if ok == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        else:
            pytest.fail("test server did not start")
        yield port
    finally:
        # SIGKILL: a frozen server (the fault under test) cannot handle SIGTERM.
        process.kill()
        process.wait(10)


async def _health(port: int) -> int | str:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=HEALTH_TIMEOUT) as client:
            return (
                await client.get(
                    f"http://127.0.0.1:{port}/health", headers={"Host": "localhost"}
                )
            ).status_code
    except httpx.HTTPError as exc:
        return f"no answer within {HEALTH_TIMEOUT}s ({type(exc).__name__})"


def _held(engine, sql: str, params: dict | None = None):
    """Open a transaction that takes `sql`'s lock and keeps it until released."""
    conn = engine.connect()
    conn.execute(text("SET lock_timeout = '10s'"))
    conn.execute(text(sql), params or {})
    return conn


def _release(conn) -> None:
    conn.rollback()
    conn.close()


def test_sign_in_waiting_on_a_row_lock_does_not_freeze_the_server(
    server, admin_engine, admin_session, tenant_a
):
    import httpx

    email = "freeze-signin@tenant-a.example.com"
    provision_owner(admin_session, tenant_a, email)
    party_id = admin_session.execute(
        text("SELECT id FROM parties WHERE tenant_id = :t AND email = :e"),
        {"t": str(tenant_a.id), "e": email},
    ).scalar_one()

    async def go():
        host = f"{tenant_a.slug}.localhost"
        base = f"http://127.0.0.1:{server}"
        async with httpx.AsyncClient(base_url=base, headers={"Host": host}) as client:
            page = await client.get("/admin/login")
            token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
            lock = _held(
                admin_engine,
                "SELECT id FROM parties WHERE id = :id FOR UPDATE",
                {"id": str(party_id)},
            )
            try:
                attempt = asyncio.create_task(
                    client.post(
                        "/admin/login",
                        data={
                            "username": email,
                            "password": DEFAULT_TEST_PASSWORD,
                            "csrf_token": token,
                        },
                        follow_redirects=False,
                        timeout=30,
                    )
                )
                await asyncio.sleep(1.0)  # the sign-in is now waiting on the lock
                healths = [await _health(server) for _ in range(3)]
            finally:
                _release(lock)
            response = await attempt
            return healths, response.status_code

    healths, status = asyncio.run(go())
    assert healths == [200, 200, 200], healths
    assert status == 303


@pytest.mark.parametrize("burst", [12, 24, 40, 60])
def test_burst_through_the_tenant_middleware_does_not_freeze_the_server(
    burst, server, admin_engine, admin_session, tenant_a
):
    import httpx

    tenant_slug = tenant_a.slug  # read first: a rollback expires the row
    admin_session.rollback()  # end the fixture's read transaction: it blocks LOCK

    async def get(client: httpx.AsyncClient) -> int | str:
        try:
            return (await client.get("/admin/login", timeout=30)).status_code
        except httpx.HTTPError as exc:
            return type(exc).__name__

    async def go():
        host = f"{tenant_slug}.localhost"
        base = f"http://127.0.0.1:{server}"
        async with httpx.AsyncClient(
            base_url=base,
            headers={"Host": host},
            limits=httpx.Limits(max_connections=burst),
        ) as client:
            # Every tenant lookup now waits for this lock.
            lock = _held(admin_engine, "LOCK TABLE tenants IN ACCESS EXCLUSIVE MODE")
            try:
                tasks = [asyncio.create_task(get(client)) for _ in range(burst)]
                await asyncio.sleep(1.0)
                healths = [await _health(server) for _ in range(3)]
            finally:
                _release(lock)
            return healths, await asyncio.gather(*tasks)

    healths, statuses = asyncio.run(go())
    print(f"burst={burst} health={healths} ok={statuses.count(200)}/{burst}")
    assert healths == [200, 200, 200], healths
    assert statuses == [200] * burst, statuses
