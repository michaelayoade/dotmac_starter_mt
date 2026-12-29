"""Sign-in decisions: same answer and same work for every refusal; hash upgrade.

Drives the real service through the real app on a real PostgreSQL (RLS on).
"""

from __future__ import annotations

import secrets

from conftest import csrf_token, generated_password, needs_database, sign_in
from dotmac_kernel import credential_lifecycle

pytestmark = needs_database

GENERIC = "Invalid e-mail or password"


def _counting(monkeypatch):
    real = credential_lifecycle.verify_password
    calls: list[str] = []

    def counted(password: str, password_hash: str) -> bool:
        calls.append(password_hash[:12])
        return real(password, password_hash)

    monkeypatch.setattr(credential_lifecycle, "verify_password", counted)
    return calls


def _body_without_token(text: str) -> str:
    import re

    return re.sub(r'(name="csrf_token" value=")[^"]+', r"\1X", text)


def test_wrong_unknown_inactive_and_no_credential_are_identical_and_each_hash_once(
    client_for, make_tenant, make_person, monkeypatch
):
    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "ok@example.test", good)
    make_person(tenant, "off@example.test", good, active=False)
    make_person(tenant, "nocred@example.test", None)
    make_person(tenant, "norole@example.test", good, grant=False)
    make_person(tenant, "org@example.test", good, party_type="organization")
    client = client_for(tenant)
    calls = _counting(monkeypatch)

    attempts = {
        "wrong": ("ok@example.test", generated_password()),
        "unknown": ("nobody@example.test", good),
        "inactive": ("off@example.test", good),
        "no credential": ("nocred@example.test", good),
        "organisation": ("org@example.test", good),
        "not admitted": ("norole@example.test", good),
        "NUL in e-mail": ("a\x00b@example.test", good),
        "NUL in password": ("ok@example.test", good + "\x00"),
    }
    seen: dict[str, tuple[int, str]] = {}
    for label, (email, password) in attempts.items():
        before = len(calls)
        response = sign_in(client, email, password)
        assert len(calls) - before == 1, f"{label}: exactly one hash check"
        assert "set-cookie" not in {k.lower() for k in response.headers} or (
            "access_token" not in response.headers.get("set-cookie", "")
        ), label
        seen[label] = (response.status_code, _body_without_token(response.text))
    reference = seen["wrong"]
    assert reference[0] == 200 and GENERIC in reference[1]
    for label, answer in seen.items():
        assert answer == reference, f"{label} differs from a wrong password"

    # And the real one still works, with one hash check.
    before = len(calls)
    response = sign_in(client, "OK@Example.test", good)
    assert response.status_code == 303
    assert len(calls) - before == 1


def test_oversize_fields_are_refused_without_hashing_them(
    client_for, make_tenant, make_person, monkeypatch
):
    tenant = make_tenant()
    make_person(tenant, "ok@example.test", generated_password())
    client = client_for(tenant)
    hashed: list[int] = []

    real = credential_lifecycle.verify_password
    monkeypatch.setattr(
        credential_lifecycle,
        "verify_password",
        lambda p, h: (hashed.append(len(p)), real(p, h))[1],
    )
    response = sign_in(client, "ok@example.test", "x" * 5000)
    assert response.status_code == 200 and GENERIC in response.text
    assert hashed == [1], "only the one-character dummy was hashed"


def test_a_legacy_hash_is_upgraded_on_successful_sign_in(
    client_for, make_tenant, make_person, admin_engine
):
    import base64
    import hashlib

    from sqlalchemy import text

    tenant = make_tenant()
    password = generated_password()
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    salt_b64 = base64.urlsafe_b64encode(salt).decode()
    digest_b64 = base64.urlsafe_b64encode(digest).decode()
    legacy = f"pbkdf2_sha256$210000${salt_b64}${digest_b64}"
    make_person(tenant, "legacy@example.test", None, password_hash=legacy)
    client = client_for(tenant)

    assert sign_in(client, "legacy@example.test", password).status_code == 303
    with admin_engine.connect() as conn:
        stored = conn.scalar(
            text("SELECT password_hash FROM user_credentials WHERE tenant_id = :t"),
            {"t": tenant.id},
        )
    assert stored.startswith("$argon2id$")
    # The upgraded hash still verifies.
    assert (
        sign_in(client_for(tenant), "legacy@example.test", password).status_code == 303
    )


def test_another_tenants_person_cannot_sign_in_here(
    client_for, make_tenant, make_person
):
    a, b = make_tenant(), make_tenant()
    password = generated_password()
    make_person(a, "only-a@example.test", password)
    assert sign_in(client_for(a), "only-a@example.test", password).status_code == 303
    response = sign_in(client_for(b), "only-a@example.test", password)
    assert response.status_code == 200 and GENERIC in response.text


def test_each_sign_in_issues_a_new_session_and_stores_only_a_hash(
    client_for, make_tenant, make_person, admin_engine
):
    from sqlalchemy import text

    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "twice@example.test", password)
    tokens = []
    for _ in range(2):
        client = client_for(tenant)
        response = sign_in(client, "twice@example.test", password)
        assert response.status_code == 303
        tokens.append(client.cookies.get("access_token"))
    assert tokens[0] and tokens[1] and tokens[0] != tokens[1]
    with admin_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT token_hash FROM auth_sessions WHERE tenant_id = :t"),
            {"t": tenant.id},
        ).all()
    assert len(rows) == 2
    for (stored,) in rows:
        assert stored not in tokens and all(t not in stored for t in tokens)


def test_csrf_is_required_for_sign_in(client_for, make_tenant, make_person):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "csrf@example.test", password)
    client = client_for(tenant)
    csrf_token(client)  # sets the cookie, but we send no matching field
    response = client.post(
        "/admin/login", data={"username": "csrf@example.test", "password": password}
    )
    assert response.status_code == 403
    assert "access_token" not in client.cookies
