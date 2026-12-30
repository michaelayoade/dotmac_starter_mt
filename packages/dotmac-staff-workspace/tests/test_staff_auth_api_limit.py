"""`POST /auth/login` and the sign-in page count the same attempts per account."""

from __future__ import annotations

import test_staff_auth_account_limit as page
from conftest import generated_password, needs_database

OFFICE, WIDE, _attempt = page.OFFICE, page.WIDE, page._attempt
clock = page.clock  # the fixture: the real store with a clock the test controls

pytestmark = needs_database


def test_who_signs_in_on_the_page_signs_in_here(client_for, make_tenant, make_person):
    """An address under a reserved name belongs to an account all the same."""
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "inside@office.local", password, grant=False)
    client = client_for(tenant)

    def answer(email, word):
        return client.post("/auth/login", json={"email": email, "password": word})

    signed = answer(" Inside@Office.local ", password)
    assert signed.status_code == 200, signed.text
    bearer = {"Authorization": f"Bearer {signed.json()['access_token']}"}
    me = client.get("/auth/me", headers=bearer)
    assert (me.status_code, me.json()["email"]) == (200, "inside@office.local")
    # and what is no account is told nothing more than before
    assert answer("inside@office.local", "wrong password 1").status_code == 401
    assert answer("nobody at all", password).status_code == 401


def _api(app, tenant, address, email, password):
    from fastapi.testclient import TestClient

    client = TestClient(
        app,
        base_url=f"http://{tenant.host}",
        headers={"Host": tenant.host},
        client=address,
    )
    return client.post("/auth/login", json={"email": email, "password": password})


def test_the_api_refuses_the_eleventh_attempt_even_with_the_right_password(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good, wrong = generated_password(), generated_password()
    make_person(tenant, "a@example.com", good)
    codes = [
        _api(app, tenant, OFFICE, "a@example.com", wrong).status_code for _ in range(10)
    ]
    assert codes == [401] * 10
    refused = _api(app, tenant, OFFICE, "A@Example.COM", good)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1


def test_changing_between_page_and_api_gives_no_extra_attempts(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good, wrong = generated_password(), generated_password()
    make_person(tenant, "a@example.com", good)
    for _ in range(5):
        assert _attempt(app, tenant, OFFICE, "a@example.com", wrong).status_code == 200
        assert _api(app, tenant, OFFICE, "a@example.com", wrong).status_code == 401
    assert _attempt(app, tenant, OFFICE, "a@example.com", good).status_code == 429
    assert _api(app, tenant, OFFICE, "a@example.com", good).status_code == 429


def test_an_unknown_account_is_counted_and_answered_the_same(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    make_person(tenant, "real@example.com", generated_password())
    wrong = generated_password()

    def run(email):
        return [
            (r.status_code, r.json()["message"], "retry-after" in r.headers)
            for r in (_api(app, tenant, OFFICE, email, wrong) for _ in range(12))
        ]

    real, unknown = run("real@example.com"), run("nobody@example.com")
    assert real == unknown
    assert [row[0] for row in real] == [401] * 10 + [429] * 2


def test_many_addresses_are_refused_like_a_wrong_password(
    app, clock, make_tenant, make_person
):
    tenant = make_tenant()
    good, wrong = generated_password(), generated_password()
    make_person(tenant, "a@example.com", good)
    for n in range(WIDE):
        address = (f"203.0.113.{n + 20}", 50000)
        assert _api(app, tenant, address, "a@example.com", wrong).status_code == 401
    stranger = _api(app, tenant, ("198.51.100.99", 50000), "a@example.com", good)
    assert stranger.status_code == 401
    assert "retry-after" not in stranger.headers
