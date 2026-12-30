"""Review findings 2 to 7: lock order, audit, admission, bad input, session
replacement, `next` dot segments, the startup check."""

from __future__ import annotations

import pytest
from conftest import csrf_token, generated_password, needs_database, sign_in
from dotmac_kernel import credential_lifecycle
from sqlalchemy import text
from dotmac_kernel.testing.stand_ins import stand_in


pytestmark = needs_database

LANDING = "/admin/home"


def _audit_rows(admin_engine, tenant):
    with admin_engine.connect() as conn:
        return (
            conn.execute(
                text(
                    "SELECT action, actor_type, actor_id, is_success, ip_address, "
                    "details::text AS details, entity_type, entity_id, user_agent "
                    "FROM audit_events WHERE tenant_id = :t ORDER BY created_at, id"
                ),
                {"t": tenant.id},
            )
            .mappings()
            .all()
        )


# ---- finding 2: verify first, no lock while hashing -------------------------


def test_no_row_lock_is_held_while_a_password_is_hashed(
    client_for, make_tenant, make_person, admin_engine, monkeypatch
):
    tenant = make_tenant()
    password = generated_password()
    party_id = make_person(tenant, "lock@example.test", password)
    held: list[str] = []

    def probe(label):
        # A second connection must be able to take the person's row lock now.
        with admin_engine.connect() as conn:
            try:
                conn.execute(text("SET LOCAL lock_timeout = '300ms'"))
                conn.execute(
                    text("SELECT id FROM parties WHERE id = :p FOR UPDATE NOWAIT"),
                    {"p": party_id},
                )
            except Exception:
                held.append(label)

    real_verify, real_hash = (
        credential_lifecycle.verify_password,
        credential_lifecycle.hash_password,
    )
    monkeypatch.setattr(
        credential_lifecycle,
        "verify_password",
        lambda p, h: (probe("verify"), real_verify(p, h))[1],
    )
    monkeypatch.setattr(
        credential_lifecycle,
        "hash_password",
        lambda p: (probe("hash"), real_hash(p))[1],
    )
    client = client_for(tenant)
    assert sign_in(client, "lock@example.test", password).status_code == 303
    assert held == []


def test_a_deactivation_that_lands_during_hashing_issues_no_session(
    client_for, make_tenant, make_person, admin_engine, monkeypatch
):
    tenant = make_tenant()
    password = generated_password()
    party_id = make_person(tenant, "race@example.test", password)
    real_verify = credential_lifecycle.verify_password

    def verify_then_deactivate(p, h):
        ok = real_verify(p, h)
        with admin_engine.begin() as conn:
            conn.execute(
                text("UPDATE parties SET is_active = false WHERE id = :p"),
                {"p": party_id},
            )
        return ok

    monkeypatch.setattr(credential_lifecycle, "verify_password", verify_then_deactivate)
    client = client_for(tenant)
    response = sign_in(client, "race@example.test", password)
    assert response.status_code == 200 and "access_token" not in client.cookies
    with admin_engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE tenant_id = :t"),
                {"t": tenant.id},
            )
            == 0
        )
    assert "changed_during_sign_in" in _audit_rows(admin_engine, tenant)[-1]["details"]


# ---- finding 3: audit -------------------------------------------------------


def test_success_failure_and_sign_out_are_audited_without_secrets(
    client_for, make_tenant, make_person, admin_engine
):
    tenant = make_tenant()
    password = generated_password()
    party_id = make_person(tenant, "audit@example.test", password)
    client = client_for(tenant)
    wrong = generated_password()
    typed = "typed-stranger@example.test"

    assert sign_in(client, "audit@example.test", wrong).status_code == 200
    assert sign_in(client, typed, wrong).status_code == 200
    assert sign_in(client, "audit@example.test", password).status_code == 303
    client.post("/admin/logout", data={"csrf_token": csrf_token(client)})
    # A stale cookie signing out writes nothing more.
    stale = client_for(tenant)
    stale.post("/admin/logout", data={"csrf_token": csrf_token(stale)})

    rows = _audit_rows(admin_engine, tenant)
    assert [r["action"] for r in rows] == [
        "staff_auth.signin.failure",
        "staff_auth.signin.failure",
        "staff_auth.signin.success",
        "staff_auth.signout",
    ]
    known_fail, unknown_fail, ok, out = rows
    assert known_fail["is_success"] is False and str(party_id) in known_fail["details"]
    assert unknown_fail["is_success"] is False
    assert unknown_fail["actor_type"] == "service"
    assert ok["actor_type"] == "user" and ok["actor_id"] == str(party_id)
    assert out["actor_id"] == str(party_id)
    for row in rows:
        blob = " ".join(str(v) for v in row.values())
        assert password not in blob and wrong not in blob
        assert typed not in blob and "stranger" not in blob
        assert "$argon2" not in blob
        assert row["entity_type"] == "staff_session"
    assert all(r["ip_address"] for r in rows)


def test_a_failure_record_is_committed_with_the_failed_request(
    client_for, make_tenant, make_person, admin_engine
):
    tenant = make_tenant()
    make_person(tenant, "survive@example.test", generated_password())
    sign_in(client_for(tenant), "survive@example.test", generated_password())
    # Read through a different connection: it is committed, not pending.
    assert [r["action"] for r in _audit_rows(admin_engine, tenant)] == [
        "staff_auth.signin.failure"
    ]


# ---- finding 4: admission ---------------------------------------------------


def test_a_person_without_staff_admission_gets_the_generic_refusal_and_no_session(
    client_for, make_tenant, make_person, admin_engine
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "norole@example.test", password, grant=False)
    client = client_for(tenant)
    response = sign_in(client, "norole@example.test", password)
    assert response.status_code == 200 and "Invalid e-mail or password" in response.text
    assert "access_token" not in client.cookies
    assert "set-cookie" not in {k.lower() for k in response.headers} or (
        "access_token" not in response.headers["set-cookie"]
    )
    with admin_engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE tenant_id = :t"),
                {"t": tenant.id},
            )
            == 0
        )
    assert "not_admitted" in _audit_rows(admin_engine, tenant)[0]["details"]


# ---- finding 5: invalid characters -----------------------------------------


@pytest.mark.parametrize(
    "email,password",
    [
        ("a\x00b@example.test", "x" * 14),
        ("ok@example.test", "pass\x00word-long"),
        ("\x00", "\x00"),
        ("ok@example.test\x00", generated_password()),
    ],
)
def test_nul_in_either_field_is_the_generic_refusal_not_a_500(
    email, password, client_for, make_tenant, make_person
):
    tenant = make_tenant()
    make_person(tenant, "ok@example.test", generated_password())
    client = client_for(tenant)
    response = sign_in(client, email, password)
    assert response.status_code == 200
    assert "Invalid e-mail or password" in response.text


def test_text_that_cannot_be_encoded_is_refused_by_the_service():
    from dotmac_staff_workspace.signin.service import _clean

    assert _clean("fine@example.test", 320)
    assert not _clean("lone\ud800surrogate", 320)
    assert not _clean("nul\x00", 320)
    assert not _clean("x" * 321, 320)


# ---- finding 6: session replacement and `next` ------------------------------


def test_signing_in_again_ends_the_browsers_old_session(
    client_for, make_tenant, make_person, admin_engine
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "again@example.test", password)
    client = client_for(tenant)
    assert sign_in(client, "again@example.test", password).status_code == 303
    first = client.cookies.get("access_token")
    assert sign_in(client, "again@example.test", password).status_code == 303
    second = client.cookies.get("access_token")
    assert first and second and first != second
    assert client.get(LANDING).status_code == 200
    replay = client_for(tenant)
    replay.cookies.set("access_token", first)
    assert replay.get(LANDING).status_code == 302
    with admin_engine.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM auth_sessions "
                    "WHERE tenant_id = :t AND revoked_at IS NOT NULL"
                ),
                {"t": tenant.id},
            )
            == 1
        )


def test_a_failed_attempt_does_not_end_the_existing_session(
    client_for, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "keep@example.test", password)
    client = client_for(tenant)
    assert sign_in(client, "keep@example.test", password).status_code == 303
    assert sign_in(client, "keep@example.test", generated_password()).status_code == 200
    assert client.get(LANDING).status_code == 200


@pytest.mark.parametrize(
    "outside",
    [
        "/admin/../evil",
        "/admin/./home",
        "/admin/%2e%2e/evil",
        "/admin/%2E%2E/evil",
        "/admin/%252e%252e/evil",
        "/admin/%25252e%25252e/evil",
        "/admin/%2e/home",
        "/admin/home/%2e%2e/%2e%2e/evil",
        "/admin/%5cevil",
        "/admin/%0d%0aSet-Cookie:x=1",
        "/admin/%00",
        "/admin/%zz",
        "/admin/h\u00f6me",
        "/admin%2f%2e%2e%2fevil",
        "/%2f/evil.example",
        "/admin/a%3F/../../x",
        "/admin/a%23/../../x",
        "/admin/a%253F/../../x",
        "/admin/a%3F/%2e%2e/%2e%2e/x",
        "/admin/ok/%2e%2e%2f..%2fx",
        "/admin/%2e%2e/x",
        "/%09/e?x=1",
        "/other/home?search=john%20smith",  # a path outside the facet
    ],
)
def test_dot_segments_encoded_or_not_are_refused(
    outside, client_for, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "dots@example.test", password)
    client = client_for(tenant)
    response = sign_in(client, "dots@example.test", password, next_url=outside)
    assert response.status_code == 303 and response.headers["location"] == LANDING


@pytest.mark.parametrize(
    "wanted",
    [
        "/admin/home?q=a%2Fb&r=%20x",
        "/admin/customers?search=john%20smith",
        "/admin/customers?search=a%26b",
        "/admin/customers?next=http%3A%2F%2Fexample.test%2Fx",
    ],
)
def test_an_accepted_next_is_not_encoded_again(
    wanted, client_for, make_tenant, make_person
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "enc@example.test", password)
    client = client_for(tenant)
    response = sign_in(client, "enc@example.test", password, next_url=wanted)
    assert response.headers["location"] == wanted


# ---- finding 7: startup check ----------------------------------------------


@pytest.mark.parametrize(
    ("routes", "ok"),
    [
        ("POST /admin/login, POST /auth/login, POST /auth/register", True),
        ("/admin/login, /auth/login, /auth/register", True),
        ("POST /x, POST /admin/login, POST /auth/login, POST /auth/register", True),
        ("POST /admin/login, POST /auth/register", False),
        ("POST /auth/login, POST /auth/register", False),
        ("POST /admin/login, POST /auth/login", False),
        ("", False),
        ("POST /admin/logout, POST /auth/login, POST /auth/register", False),
        ("POST /other/login, POST /auth/login, POST /auth/register", False),
        ("GET /admin/login, POST /auth/login, POST /auth/register", False),
    ],
)
def test_startup_check_needs_sign_in_and_registration_declared(routes, ok, monkeypatch):
    from dotmac_kernel.config import settings
    from dotmac_staff_workspace import rate_limit_startup_check

    monkeypatch.setattr(settings, "anonymous_rate_limit_routes", routes)
    errors = rate_limit_startup_check()()
    assert (errors == []) is ok
    if not ok:
        assert "ANONYMOUS_RATE_LIMIT_ROUTES" in errors[0]


@pytest.mark.parametrize(
    "environment", [None, "", "staging", "prd", "Production", "prod"]
)
def test_production_or_nothing_stated_refuses_missing_limits(environment, monkeypatch):
    from dotmac_kernel.config import settings
    from dotmac_staff_workspace import rate_limit_startup_check

    monkeypatch.setattr(settings, "anonymous_rate_limit_routes", "")
    stated = set(settings.model_fields_set)
    if environment is None:
        stated.discard("environment")
    else:
        monkeypatch.setattr(settings, "environment", environment)
        stated.add("environment")
    monkeypatch.setattr(settings, "__pydantic_fields_set__", stated)
    if settings.is_production:  # the kernel refuses on the returned errors
        assert len(rate_limit_startup_check()()) == 3
    else:
        with pytest.raises(RuntimeError, match="ANONYMOUS_RATE_LIMIT_ROUTES"):
            rate_limit_startup_check()()


@pytest.mark.parametrize("stated", [True, False])
def test_the_app_does_not_start_without_limits_unless_it_states_development(
    stated, monkeypatch
):
    import staff_auth_harness
    from dotmac_kernel import create_app
    from dotmac_kernel.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setattr(settings, "anonymous_rate_limit_routes", "")
    if not stated:
        monkeypatch.setattr(
            settings,
            "__pydantic_fields_set__",
            settings.model_fields_set - {"environment"},
        )
    app = create_app(staff_auth_harness.assembly)
    if stated:  # ENVIRONMENT=dev, stated by the test environment: it starts
        with TestClient(app):
            pass
        return
    with pytest.raises(RuntimeError, match="ANONYMOUS_RATE_LIMIT_ROUTES"):
        with TestClient(app):
            pass


def test_registration_is_limited_whatever_it_answers(make_tenant, monkeypatch):
    """Closed, it answers 403, also to an address the form would refuse; the
    count comes before that answer, so opening registration later opens no road
    for a program that tries addresses."""
    import staff_auth_harness
    from dotmac_kernel import create_app
    from dotmac_kernel.config import settings
    from fastapi.testclient import TestClient

    monkeypatch.setattr(settings, "anonymous_rate_limit_requests", 2)
    app = create_app(staff_auth_harness.assembly)
    answers = []
    for tenant in (make_tenant(), make_tenant()):
        client = TestClient(app, base_url=f"http://{tenant.host}")
        for number in range(3):
            answer = client.post(
                "/auth/register",
                json={
                    "email": f"made-up-{number}@example.test",
                    "password": generated_password(),
                    "first_name": "Made",
                    "last_name": "Up",
                },
            )
            answers.append(answer.status_code)
            if answer.status_code == 403:
                assert answer.json()["message"] == "registration_closed"
    # each company has a count of its own
    assert answers == [403, 403, 429] * 2


# ---- low findings of the re-check ------------------------------------------


def test_replaying_an_ended_sessions_cookie_at_sign_out_records_nothing_more(
    client_for, make_tenant, make_person, admin_engine
):
    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "replay@example.test", password)
    client = client_for(tenant)
    assert sign_in(client, "replay@example.test", password).status_code == 303
    token = client.cookies.get("access_token")
    client.post("/admin/logout", data={"csrf_token": csrf_token(client)})
    for _ in range(3):
        replay = client_for(tenant)
        replay.cookies.set("access_token", token)
        response = replay.post("/admin/logout", data={"csrf_token": csrf_token(replay)})
        assert response.status_code == 303
    actions = [r["action"] for r in _audit_rows(admin_engine, tenant)]
    assert actions.count("staff_auth.signout") == 1


def test_sign_out_succeeds_when_the_person_was_deleted_meanwhile(
    client_for, make_tenant, make_person, admin_engine, monkeypatch
):
    """The person is gone between finding the session and locking them: the kernel
    refuses the lock, and signing out still lands on the login page, records no
    sign-out and ends nothing."""
    import dotmac_staff_workspace.signin.service as service
    from dotmac_kernel.identity_admin import IdentityAdminRefusal

    tenant = make_tenant()
    password = generated_password()
    make_person(tenant, "gone@example.test", password)
    client = client_for(tenant)
    assert sign_in(client, "gone@example.test", password).status_code == 303

    def person_deleted(*args, **kwargs):
        raise IdentityAdminRefusal("a party is absent")

    monkeypatch.setattr(service, "lock_parties", person_deleted)
    response = client.post("/admin/logout", data={"csrf_token": csrf_token(client)})
    assert response.status_code == 303
    actions = [r["action"] for r in _audit_rows(admin_engine, tenant)]
    assert "staff_auth.signout" not in actions


def test_admission_is_looked_at_only_after_the_password_is_right(
    client_for, make_tenant, make_person, monkeypatch
):
    import dotmac_staff_workspace.signin.service as service

    tenant = make_tenant()
    good = generated_password()
    make_person(tenant, "admitted@example.test", good)
    make_person(tenant, "norole@example.test", good, grant=False)
    calls: list[int] = []
    real = service.authorize_party
    monkeypatch.setattr(
        service,
        "authorize_party",
        stand_in(
            service.authorize_party, lambda *a, **k: (calls.append(1), real(*a, **k))[1]
        ),
    )
    client = client_for(tenant)
    wrong = generated_password()
    for email in (
        "admitted@example.test",
        "norole@example.test",
        "nobody@example.test",
    ):
        assert sign_in(client, email, wrong).status_code == 200
    assert calls == [], "a wrong password never reaches the admission check"
    assert sign_in(client, "norole@example.test", good).status_code == 200
    assert len(calls) == 1
    assert "access_token" not in client.cookies
