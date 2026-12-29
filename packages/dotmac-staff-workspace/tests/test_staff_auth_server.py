"""Finding 1, against a REAL server process.

A test client sends one request at a time on one thread, so it cannot show the
fault: a sign-in handler that does blocking database work on the event loop,
while another request holds the person's row lock until commit, stops the whole
process (`/health` included). These tests start uvicorn and send the requests at
the same moment from an async client.

Each case runs at least five times. Both fail on the old `async def` handler.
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
from conftest import generated_password, needs_database

pytestmark = needs_database

HERE = Path(__file__).resolve().parent
ROUNDS = 5
ATTEMPT_TIMEOUT = 10.0
HEALTH_TIMEOUT = 5.0


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(make_tenant, make_person):
    # Listing the data fixtures makes the server tear down FIRST: a frozen server
    # holds a row lock the tenant clean-up would otherwise wait on forever.
    import httpx

    port = _free_port()
    process = subprocess.Popen(  # noqa: S603 (fixed argv, own interpreter)
        [sys.executable, str(HERE / "staff_auth_server.py"), str(port)],
        cwd=HERE,
        # These tests are about row locks under concurrent sign-ins of one account,
        # not about the per-account limit (test_staff_auth_account_limit.py).
        env={**os.environ, "ANONYMOUS_RATE_LIMIT_ACCOUNT_REQUESTS": "100000"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if process.poll() is not None:
                pytest.fail("test server exited during start")
            try:
                if (
                    httpx.get(
                        f"http://127.0.0.1:{port}/health",
                        headers={"Host": "localhost"},
                        timeout=1,
                    ).status_code
                    == 200
                ):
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


async def _attempt(port, host, email, password):
    import httpx

    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Host": host},
        timeout=ATTEMPT_TIMEOUT,
    ) as client:
        page = await client.get("/admin/login")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        response = await client.post(
            "/admin/login",
            data={"username": email, "password": password, "csrf_token": token},
        )
        return response.status_code


async def _health(port):
    import httpx

    async with httpx.AsyncClient(timeout=HEALTH_TIMEOUT) as client:
        return (
            await client.get(
                f"http://127.0.0.1:{port}/health", headers={"Host": "localhost"}
            )
        ).status_code


def _round(port, tenant, email, passwords):
    async def go():
        statuses = await asyncio.gather(
            *[_attempt(port, tenant.host, email, p) for p in passwords],
            return_exceptions=True,
        )
        return statuses, await _health(port)

    return asyncio.run(go())


def test_two_correct_sign_ins_at_once_do_not_freeze_the_server(
    server, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "both@example.test", password)
    for round_number in range(ROUNDS):
        statuses, health = _round(
            server, tenant, "both@example.test", [password, password]
        )
        assert statuses == [200, 200] or all(s in (200, 303) for s in statuses), (
            round_number,
            statuses,
        )
        assert health == 200, round_number


def test_one_correct_and_four_wrong_on_the_same_email_do_not_freeze_the_server(
    server, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "mixed@example.test", password)
    for round_number in range(ROUNDS):
        wrong = [generated_password() for _ in range(4)]
        statuses, health = _round(
            server, tenant, "mixed@example.test", [password, *wrong]
        )
        # httpx does not follow redirects here: 200 is a refusal, 303 is success.
        assert not any(isinstance(s, Exception) for s in statuses), (
            round_number,
            statuses,
        )
        assert statuses[0] == 303, (round_number, statuses)
        assert statuses[1:] == [200, 200, 200, 200], (round_number, statuses)
        assert health == 200, round_number


async def _browser(port, host, email, password):
    """A signed-in browser: returns (client, csrf token)."""
    import httpx

    client = httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Host": host},
        timeout=ATTEMPT_TIMEOUT,
    )
    page = await client.get("/admin/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    response = await client.post(
        "/admin/login",
        data={"username": email, "password": password, "csrf_token": token},
    )
    assert response.status_code == 303
    return client, token


def test_two_browsers_swapping_users_at_the_same_moment_do_not_deadlock(
    server, make_tenant, make_person
):
    """A is signed in as X and signs in as Y while B (signed in as Y) signs in as X.
    Locking the new person and then the old session's owner, in opposite orders,
    deadlocks and one of them gets a 500."""
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "x@example.test", password)
    make_person(tenant, "y@example.test", password)

    async def swap():
        a, a_token = await _browser(server, tenant.host, "x@example.test", password)
        b, b_token = await _browser(server, tenant.host, "y@example.test", password)
        try:
            tokens = []
            for client in (a, b):
                page = await client.get("/admin/login")
                tokens.append(
                    re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
                )
            a_token, b_token = tokens
            return await asyncio.gather(
                a.post(
                    "/admin/login",
                    data={
                        "username": "y@example.test",
                        "password": password,
                        "csrf_token": a_token,
                    },
                ),
                b.post(
                    "/admin/login",
                    data={
                        "username": "x@example.test",
                        "password": password,
                        "csrf_token": b_token,
                    },
                ),
            )
        finally:
            await a.aclose()
            await b.aclose()

    for round_number in range(10):
        responses = asyncio.run(swap())
        assert [r.status_code for r in responses] == [303, 303], round_number
