"""Sign-in attempts per account and address, counted in the shared PostgreSQL store.

The limit is 10 attempts per account and address in a fixed 15-minute window (a
kernel setting). These tests run the real sign-in route and the real
`PostgresRateLimitStore` (table `rate_limit_buckets`) with a clock they control:
- the 11th attempt is refused, whether or not the account exists, with the same
  answer, and the e-mail is never stored;
- another account, and the same account from another address, are not affected;
- a lock ends at the window edge at the latest, however long the attacker goes on;
- a store that cannot count refuses (503), it never lets the attempt through.
"""

from __future__ import annotations

import re

import pytest
from conftest import csrf_token, generated_password, needs_database

pytestmark = needs_database

WINDOW = 900
WIDE = 15
BROWSER = 4
OFFICE = ("203.0.113.10", 50000)
ELSEWHERE = ("198.51.100.20", 50000)


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(app, monkeypatch):
    from dotmac_kernel.config import settings
    from dotmac_kernel.middleware.rate_limit import (
        AccountAttemptLimit,
        PostgresRateLimitStore,
    )

    clock = Clock()
    store = PostgresRateLimitStore(
        key_secret=settings.anonymous_rate_limit_key_secret, clock=clock
    )
    monkeypatch.setattr(
        app.state,
        "account_attempts",
        AccountAttemptLimit(
            store=store,
            requests=10,
            window_seconds=WINDOW,
            wide_requests=WIDE,
            wide_window_seconds=3600,
            browser_requests=BROWSER,
            browser_window_seconds=3600,
        ),
    )
    return clock


def _attempt(app, tenant, address, email, password):
    from fastapi.testclient import TestClient

    client = TestClient(
        app,
        base_url=f"http://{tenant.host}",
        headers={"Host": tenant.host},
        follow_redirects=False,
        client=address,
    )
    form = {"username": email, "password": password, "csrf_token": csrf_token(client)}
    return client.post("/admin/login", data=form)


def _shape(response) -> tuple[int, str, bool]:
    """What a browser can see, with the one-time token and the time left removed."""
    page = re.sub(r'value="[^"]*"', 'value=""', response.text)
    return response.status_code, page, "retry-after" in response.headers


def test_the_eleventh_attempt_is_refused_even_with_the_right_password(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "a@example.test", good)
    wrong = generated_password()
    codes = [
        _attempt(app, tenant, OFFICE, "a@example.test", wrong).status_code
        for _ in range(10)
    ]
    assert codes == [200] * 10
    refused = _attempt(app, tenant, OFFICE, "a@example.test", good)
    assert refused.status_code == 429
    assert 1 <= int(refused.headers["retry-after"]) <= WINDOW
    # Spelling variants are the same account.
    variant = _attempt(app, tenant, OFFICE, " A@Example.TEST ", good)
    assert variant.status_code == 429


def test_the_answer_is_the_same_whether_or_not_the_account_exists(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    make_person(tenant, "real@example.test", generated_password())
    wrong = generated_password()
    seen = {}
    for email in ("real@example.test", "nobody@example.test"):
        for _ in range(10):
            _attempt(app, tenant, OFFICE, email, wrong)
        seen[email] = _attempt(app, tenant, OFFICE, email, wrong)
    assert seen["real@example.test"].status_code == 429
    assert _shape(seen["real@example.test"]) == _shape(seen["nobody@example.test"])
    assert (
        seen["real@example.test"].headers["retry-after"]
        == seen["nobody@example.test"].headers["retry-after"]
    )


def test_another_account_and_another_address_are_not_affected(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "victim@example.test", good)
    make_person(tenant, "colleague@example.test", good)
    for _ in range(11):
        _attempt(app, tenant, OFFICE, "victim@example.test", generated_password())
    assert _attempt(app, tenant, OFFICE, "victim@example.test", good).status_code == 429
    # The same office signs in as a colleague; the victim signs in from home.
    assert (
        _attempt(app, tenant, OFFICE, "colleague@example.test", good).status_code == 303
    )
    assert (
        _attempt(app, tenant, ELSEWHERE, "victim@example.test", good).status_code == 303
    )


def test_an_attacker_cannot_keep_a_lock_past_the_window(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "victim@example.test", good)
    start = clock.now
    # Attack through most of the window: attempts only count, they never extend it.
    last = None
    for step in range(60):
        clock.now = start + step * 14
        last = _attempt(app, tenant, OFFICE, "victim@example.test", "x" * 20)
    assert last.status_code == 429
    assert int(last.headers["retry-after"]) <= WINDOW
    # Past the window edge the person gets in, the attack notwithstanding.
    clock.now = (int(start // WINDOW) + 1) * WINDOW + 1
    assert _attempt(app, tenant, OFFICE, "victim@example.test", good).status_code == 303


def test_the_e_mail_is_never_stored(app, clock, make_tenant, make_person, admin_engine):
    from sqlalchemy import text

    tenant = make_tenant()
    make_person(tenant, "private.person@example.test", generated_password())
    _attempt(app, tenant, OFFICE, "private.person@example.test", "x" * 20)
    with admin_engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM rate_limit_buckets")).fetchall()
    assert rows
    dump = " ".join(str(value) for row in rows for value in row)
    assert "private.person" not in dump and OFFICE[0] not in dump


def test_a_store_that_cannot_count_refuses_the_attempt(
    app, clock, make_tenant, make_person, monkeypatch
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "a@example.test", good)

    def broken(*args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(app.state.account_attempts.store, "hit", broken)
    refused = _attempt(app, tenant, OFFICE, "a@example.test", good)
    assert refused.status_code == 503
    assert refused.headers["retry-after"] == "5"
    assert "set-cookie" not in refused.headers


# -- the account from any address ---------------------------------------------


def _address(n: int) -> tuple[str, int]:
    return (f"192.0.2.{n}", 40000)


def _flood(app, tenant, email, count):
    """Wrong passwords for one account from many addresses, two per address."""
    for n in range(count):
        _attempt(app, tenant, _address(1 + n // 2), email, generated_password())


def _owner_browser(app, tenant, address, email, password):
    """A persistent browser (keeps its cookies) that has signed in once."""
    from fastapi.testclient import TestClient

    client = TestClient(
        app,
        base_url=f"http://{tenant.host}",
        headers={"Host": tenant.host},
        follow_redirects=False,
        client=address,
    )
    form = {"username": email, "password": password, "csrf_token": csrf_token(client)}
    assert client.post("/admin/login", data=form).status_code == 303
    return client


def _again(client, email, password):
    form = {"username": email, "password": password, "csrf_token": csrf_token(client)}
    return client.post("/admin/login", data=form)


def test_a_stranger_over_the_account_budget_gets_the_ordinary_refusal(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    _flood(app, tenant, "owner@example.test", WIDE)
    stranger = _attempt(app, tenant, _address(90), "owner@example.test", good)
    ordinary = _attempt(app, tenant, _address(91), "other@example.test", good)
    # Not signed in, though the password was right; and no sign that a limit applied.
    assert stranger.status_code == 200 and "set-cookie" not in stranger.headers
    assert "retry-after" not in stranger.headers
    assert _shape(stranger) == _shape(ordinary)


def test_the_answer_is_the_same_for_an_account_that_does_not_exist(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    make_person(tenant, "real@example.test", generated_password())
    shapes = {}
    for email in ("real@example.test", "nobody@example.test"):
        _flood(app, tenant, email, WIDE)
        shapes[email] = _shape(
            _attempt(app, tenant, _address(90), email, generated_password())
        )
    assert shapes["real@example.test"] == shapes["nobody@example.test"]


def test_a_browser_that_signed_in_before_is_not_locked_out(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    owner = _owner_browser(app, tenant, _address(200), "owner@example.test", good)
    _flood(app, tenant, "owner@example.test", WIDE + 10)
    assert (
        _attempt(app, tenant, _address(90), "owner@example.test", good).status_code
        == 200
    )
    assert _again(owner, "owner@example.test", good).status_code == 303
    # The cookie is no key to the password: a known browser still needs it.
    assert _again(owner, "owner@example.test", generated_password()).status_code == 200


def test_the_cookie_holds_no_secret_and_is_for_one_account_only(
    app, clock, make_tenant, make_person, admin_engine
):
    from sqlalchemy import text

    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    make_person(tenant, "other@example.test", good)
    owner = _owner_browser(app, tenant, _address(200), "owner@example.test", good)
    names = [n for n in owner.cookies if n.startswith("dmkb_")]
    assert len(names) == 1
    value = owner.cookies[names[0]]
    with admin_engine.connect() as conn:
        party = conn.execute(
            text("SELECT id::text FROM parties WHERE tenant_id = :t AND email = :e"),
            {"t": tenant.id, "e": "owner@example.test"},
        ).scalar_one()
        digest = conn.execute(
            text(
                "SELECT password_hash FROM user_credentials WHERE party_id::text = :p"
            ),
            {"p": party},
        ).scalar_one()
    for secret in (good, digest, party, "owner@example.test"):
        assert secret not in value and secret not in names[0]
    # The same value presented for another account does not exempt that account.
    from dotmac_kernel.known_browser import account_name, cookie_name

    other = cookie_name(account_name(str(tenant.id), "other@example.test"))
    owner.cookies.set(other, value)
    _flood(app, tenant, "other@example.test", WIDE + 5)
    assert _again(owner, "other@example.test", good).status_code == 200


def test_a_password_change_revokes_the_known_browser(
    app, clock, make_tenant, make_person, admin_engine
):
    from dotmac_kernel.security import hash_password
    from sqlalchemy import text

    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    owner = _owner_browser(app, tenant, _address(200), "owner@example.test", good)
    new = generated_password()
    with admin_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE user_credentials SET password_hash = :h " "WHERE tenant_id = :t"
            ),
            {"h": hash_password(new), "t": tenant.id},
        )
    _flood(app, tenant, "owner@example.test", WIDE + 5)
    refused = _again(owner, "owner@example.test", new)
    assert refused.status_code == 200 and "set-cookie" not in refused.headers


def test_a_known_browser_has_a_budget_of_its_own(app, clock, make_tenant, make_person):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    owner = _owner_browser(app, tenant, _address(200), "owner@example.test", good)
    _flood(app, tenant, "owner@example.test", WIDE + 5)
    # A stolen cookie guessing from anywhere: BROWSER attempts, then the ordinary
    # refusal, even with the right password.
    codes = [
        _again(owner, "owner@example.test", generated_password()).status_code
        for _ in range(BROWSER)
    ]
    assert codes == [200] * BROWSER
    refused = _again(owner, "owner@example.test", good)
    assert refused.status_code == 200 and "set-cookie" not in refused.headers
    # Its budget is a window, not a ban: the owner is back after it.
    clock.now += 3600 + 1
    assert _again(owner, "owner@example.test", good).status_code == 303


def test_signing_out_on_one_device_leaves_the_other_known(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "owner@example.test", good)
    phone = _owner_browser(app, tenant, _address(200), "owner@example.test", good)
    laptop = _owner_browser(app, tenant, _address(201), "owner@example.test", good)
    phone.post("/admin/logout", data={"csrf_token": csrf_token(phone)})
    _flood(app, tenant, "owner@example.test", WIDE + 5)
    # An ordinary sign-out ends no known browser: neither the one that signed out
    # nor the other. (Only a password change does, here; "sign out everywhere"
    # waits for its own stored value, see owner-recovery-design.md.)
    assert _again(laptop, "owner@example.test", good).status_code == 303
    assert _again(phone, "owner@example.test", good).status_code == 303
