"""The second sign-in step over the composed application, and what ends a session.

Needs PostgreSQL (see conftest). The app key is made for the run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from conftest import csrf_token, generated_password, needs_database, sign_in

pytestmark = needs_database


@pytest.fixture(autouse=True)
def _app_key() -> Iterator[None]:
    from cryptography.fernet import Fernet
    from dotmac_kernel import settings_crypto

    settings_crypto.install_app_keys(
        [
            settings_crypto.AppKey(
                key_id="test-run",
                active=True,
                settings_key=Fernet.generate_key().decode(),
                outside_public=b"\0" * 32,
            )
        ]
    )
    yield
    settings_crypto.clear_app_keys()


@pytest.fixture
def required_admin(make_tenant, make_person, admin_engine):
    """An administrator for whom the step applies (the default)."""
    from sqlalchemy import text

    tenant = make_tenant()
    with admin_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM second_step_role_rules WHERE tenant_id = :t"),
            {"t": tenant.id},
        )
    password = generated_password()
    person = make_person(tenant, "admin@example.test", password)
    return tenant, person, password


def _enrolment_code(tenant, person) -> str:
    from dotmac_kernel import second_factor
    from dotmac_kernel.session_runtime import resolve_database_runtime

    with resolve_database_runtime().tenant_session(tenant.id) as db:
        return second_factor.issue_ticket(
            db,
            tenant_id=tenant.id,
            party_id=person,
            kind=second_factor.Ticket.ENROLMENT_CODE,
        )


def _shown_secret(page) -> str:
    found = re.search(r"\?secret=([A-Z2-7]+)", page.text)
    assert found, "no authenticator key on the enrolment page"
    return found.group(1)


def _now_code(secret: str) -> str:
    from dotmac_kernel import second_factor

    return second_factor.totp_code(
        secret, second_factor.current_step(datetime.now(UTC))
    )


def _submit(client, page, **fields):
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    return client.post(
        "/admin/login", data={"csrf_token": token, "step": "1", **fields}
    )


def test_the_password_alone_gives_an_administrator_no_session(
    client_for, required_admin
) -> None:
    tenant, _person, password = required_admin
    client = client_for(tenant)
    page = sign_in(client, "admin@example.test", password)
    assert page.status_code == 200
    assert "access_token" not in client.cookies
    api = client.post(
        "/auth/login", json={"email": "admin@example.test", "password": password}
    )
    assert api.status_code == 403
    assert api.json()["detail"] == "second_step_enrolment_required"


def test_enrolment_needs_the_enrolment_code_then_signs_in(
    client_for, required_admin
) -> None:
    tenant, person, password = required_admin
    client = client_for(tenant)
    page = sign_in(client, "admin@example.test", password)
    secret = _shown_secret(page)
    refused = _submit(
        client, page, enrolment_code="AAAAA-AAAAA", code=_now_code(secret)
    )
    assert "access_token" not in client.cookies
    done = _submit(
        client,
        refused,
        enrolment_code=_enrolment_code(tenant, person),
        code=_now_code(secret),
    )
    assert done.status_code == 200
    assert "Recovery codes" in done.text
    assert client.get("/auth/sessions").status_code == 401  # a cookie is no header
    token = client.cookies["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/auth/me", headers=headers).status_code == 200


def test_two_pending_sign_ins_see_two_keys(client_for, required_admin) -> None:
    tenant, _person, password = required_admin
    first = sign_in(client_for(tenant), "admin@example.test", password)
    second = sign_in(client_for(tenant), "admin@example.test", password)
    assert _shown_secret(first) != _shown_secret(second)


def test_an_unproved_session_stops_when_the_step_becomes_required(
    client_for, make_tenant, make_person, admin_engine
) -> None:
    from sqlalchemy import text

    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "admin@example.test", password)
    client = client_for(tenant)
    token = client.post(
        "/auth/login", json={"email": "admin@example.test", "password": password}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/auth/me", headers=headers).status_code == 200
    with admin_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM second_step_role_rules WHERE tenant_id = :t"),
            {"t": tenant.id},
        )
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_a_withdrawn_session_is_refused_on_pages_and_api(
    client_for, make_tenant, make_person
) -> None:
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "admin@example.test", password)
    client = client_for(tenant)
    assert sign_in(client, "admin@example.test", password).status_code == 303
    token = client.cookies["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.delete("/auth/sessions", headers=headers).status_code == 204
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get("/admin/home").status_code == 302


def test_a_one_time_link_sets_a_password_once(
    client_for, make_tenant, make_person
) -> None:
    from dotmac_kernel import one_time_links
    from dotmac_kernel.session_runtime import resolve_database_runtime

    tenant = make_tenant()
    person = make_person(tenant, "new@example.test", None, grant=False)
    with resolve_database_runtime().tenant_session(tenant.id) as db:
        link = one_time_links.issue(
            db,
            tenant_id=tenant.id,
            party_id=person,
            purpose=one_time_links.INVITATION,
        )
    client = client_for(tenant)
    chosen = generated_password()
    form = {"link": link, "password": chosen, "confirm": chosen}
    form["csrf_token"] = csrf_token(client)
    assert client.post("/admin/login", data=form).status_code == 303
    again = client.post("/admin/login", data=form)
    assert "no longer works" in again.text
    assert (
        client.post(
            "/auth/login", json={"email": "new@example.test", "password": chosen}
        ).status_code
        == 200
    )
