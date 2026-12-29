"""Browser behaviour: safe `next`, sign-out, attempt limit, cookie, headers, secrecy."""

from __future__ import annotations

import logging

import pytest
from conftest import csrf_token, generated_password, needs_database, sign_in

pytestmark = needs_database

LANDING = "/admin/home"


@pytest.fixture
def signed_in(client_for, make_tenant, make_person):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "staff@example.test", password)
    client = client_for(tenant)
    response = sign_in(client, "staff@example.test", password)
    assert response.status_code == 303 and response.headers["location"] == LANDING
    return tenant, client, password


@pytest.mark.parametrize(
    "outside",
    [
        "https://evil.example/admin",
        "http://evil.example",
        "//evil.example/admin",
        "/\\evil.example",
        "/admin\\evil.example",
        "/other/area",
        "/admin@evil.example",
        "javascript:alert(1)",
        "/admin/home\r\nSet-Cookie: x=1",
        "/admin/home\tx",
        "admin/home",
        "",
    ],
)
def test_a_next_outside_the_facet_is_refused_on_submit_and_on_the_page(
    outside, client_for, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "next@example.test", password)
    client = client_for(tenant)

    page = client.get("/admin/login", params={"next": outside})
    assert page.status_code == 200
    assert f'name="next" value="{LANDING}"' in page.text

    response = sign_in(client, "next@example.test", password, next_url=outside)
    assert response.status_code == 303
    assert response.headers["location"] == LANDING


def test_a_next_inside_the_facet_is_kept(client_for, make_tenant, make_person):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "keep@example.test", password)
    client = client_for(tenant)
    response = sign_in(
        client, "keep@example.test", password, next_url="/admin/home?x=1"
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/home?x=1"


def test_sign_in_sets_a_hardened_cookie_and_nothing_is_cacheable(signed_in, client_for):
    tenant, client, _ = signed_in
    fresh = client_for(tenant)
    page = fresh.get("/admin/login")
    assert page.headers["cache-control"] == "no-store"
    assert page.headers.get("x-content-type-options") == "nosniff"
    csp = page.headers.get("content-security-policy", "")
    assert (
        "script-src 'self'" in csp
        and "unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    )
    assert "<script" not in page.text and " style=" not in page.text

    token = csrf_token(fresh)
    response = fresh.post(
        "/admin/login",
        data={
            "username": "staff@example.test",
            "password": "wrong-" + token[:6],
            "csrf_token": token,
        },
    )
    assert response.headers["cache-control"] == "no-store"


def test_the_session_cookie_flags(client_for, make_tenant, make_person):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "flags@example.test", password)
    client = client_for(tenant)
    response = sign_in(client, "flags@example.test", password)
    cookie = response.headers["set-cookie"].lower()
    assert "access_token=" in cookie
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert response.headers["cache-control"] == "no-store"


def test_the_landing_needs_the_session_and_the_session_opens_it(signed_in, client_for):
    tenant, client, _ = signed_in
    assert client.get(LANDING).status_code == 200
    anonymous = client_for(tenant).get(LANDING)
    assert anonymous.status_code == 302
    assert anonymous.headers["location"].startswith("/admin/login")


def test_sign_out_ends_the_session_everywhere(signed_in, client_for, admin_engine):
    from sqlalchemy import text

    tenant, client, _ = signed_in
    token = client.cookies.get("access_token")
    assert token

    # No proof, no logout.
    assert client.post("/admin/logout").status_code == 403
    assert client.get(LANDING).status_code == 200

    response = client.post("/admin/logout", data={"csrf_token": csrf_token(client)})
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    assert "access_token" not in client.cookies

    with admin_engine.connect() as conn:
        revoked = conn.scalar(
            text(
                "SELECT count(*) FROM auth_sessions "
                "WHERE tenant_id = :t AND revoked_at IS NOT NULL"
            ),
            {"t": tenant.id},
        )
    assert revoked == 1

    # The old cookie, replayed by hand, is dead.
    replay = client_for(tenant)
    replay.cookies.set("access_token", token)
    denied = replay.get(LANDING)
    assert denied.status_code == 302 and denied.headers["location"].startswith(
        "/admin/login"
    )


def test_sign_out_without_any_session_still_lands_on_the_login_page(
    client_for, make_tenant
):
    client = client_for(make_tenant())
    response = client.post("/admin/logout", data={"csrf_token": csrf_token(client)})
    assert (
        response.status_code == 303 and response.headers["location"] == "/admin/login"
    )


def test_a_session_from_one_tenant_does_nothing_on_another(
    signed_in, client_for, make_tenant
):
    _, client, _ = signed_in
    other = client_for(make_tenant())
    other.cookies.set("access_token", client.cookies.get("access_token"))
    denied = other.get(LANDING)
    assert denied.status_code == 302 and denied.headers["location"].startswith(
        "/admin/login"
    )
    # Logging out on the other host does not end the first tenant's session.
    other.post("/admin/logout", data={"csrf_token": csrf_token(other)})
    assert client.get(LANDING).status_code == 200


def test_the_attempt_limit_refuses_the_next_attempt_and_is_per_tenant_and_route(
    monkeypatch, make_tenant, make_person
):
    """Own app instance so its limiter budget (3 per window) is not shared."""
    import staff_auth_harness
    from dotmac_kernel import app_factory, create_app
    from fastapi.testclient import TestClient

    monkeypatch.setattr(app_factory.settings, "anonymous_rate_limit_requests", 3)
    limited = create_app(staff_auth_harness.assembly)
    one, two = make_tenant(), make_tenant()
    password = generated_password()
    make_person(one, "limit@example.test", password)

    def client(tenant):
        return TestClient(
            limited,
            base_url=f"http://{tenant.host}",
            headers={"Host": tenant.host},
            follow_redirects=False,
        )

    first = client(one)
    wrong = generated_password()
    answers = [
        sign_in(first, "limit@example.test", wrong).status_code for _ in range(3)
    ]
    assert answers == [200, 200, 200]
    blocked = sign_in(first, "limit@example.test", password)  # even the right password
    assert blocked.status_code == 429
    assert "access_token" not in first.cookies
    assert "retry-after" in {k.lower() for k in blocked.headers}
    # Another tenant has its own budget; GET of the page is not counted.
    assert sign_in(client(two), "limit@example.test", wrong).status_code == 200
    assert first.get("/admin/login").status_code == 200


def test_the_password_never_reaches_a_response_log_or_error(
    monkeypatch, client_for, make_tenant, make_person, caplog, capfd
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "quiet@example.test", password)
    client = client_for(tenant)
    caplog.set_level(logging.DEBUG)

    wrong = generated_password()
    bodies = []
    for attempt in (wrong, password, ""):
        response = sign_in(client, "quiet@example.test", attempt)
        bodies.append(response.text)
        bodies.append(str(dict(response.headers)))
        bodies.append(str(client.cookies.items()))

    # A failure deep inside the service: the response and the logs must not echo it.
    import dotmac_staff_workspace.signin.service as service

    def boom(*args, **kwargs):
        raise RuntimeError("storage failed")

    monkeypatch.setattr(service, "_issue_session", boom)
    other = client_for(tenant)
    try:
        failed = sign_in(other, "quiet@example.test", wrong)
        bodies.append(failed.text)
    except RuntimeError as exc:  # TestClient re-raises server errors
        bodies.append(str(exc))

    captured = capfd.readouterr()
    haystack = "\n".join(
        [
            *bodies,
            caplog.text,
            captured.out,
            captured.err,
            *(
                str(r.args) + r.getMessage() + str(r.__dict__.get("extra", ""))
                for r in caplog.records
            ),
        ]
    )
    assert password not in haystack
    assert wrong not in haystack
