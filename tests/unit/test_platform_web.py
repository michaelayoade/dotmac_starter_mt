"""The platform administration surface: plane separation, guards, and writes.

The load-bearing property here is not "the screens render" — it is that the two
administrative planes cannot be crossed. A tenant admin holds a perfectly valid
session cookie; it must buy them nothing on `/platform/*`, and the surface must
not even appear to exist off the platform host.
"""

from __future__ import annotations

import functools
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from dotmac_kernel import platform_auth
from dotmac_kernel.app_health import (
    DEPLOYMENT,
    ORGANISATION,
    HealthAction,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.config import settings
from dotmac_kernel.db import get_db, get_platform_db
from dotmac_kernel.deps import get_db as deps_get_db
from dotmac_kernel.deps import get_platform_db as deps_get_platform_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.flag_models import FeatureFlagOverride
from dotmac_kernel.models_platform import (
    PlatformAdmin,
    PlatformAuditEvent,
    PlatformSession,
)
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.monitoring import MonitoringSettings
from dotmac_kernel.platform_web import PLATFORM_COOKIE
from dotmac_kernel.platform_web import router as platform_router
from dotmac_kernel.security import hash_password, hash_token
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

_HOST = "localhost"


@pytest.fixture(autouse=True)
def _root_domain(monkeypatch):
    monkeypatch.setattr(settings, "platform_root_domain", _HOST)


@pytest.fixture()
def platform_admin(db) -> PlatformAdmin:
    row = PlatformAdmin(
        email="ops@platform.example.com",
        password_hash=hash_password("platform-password"),
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture()
def client(db) -> TestClient:
    """The platform router on a bare app.

    Same reasoning as `test_admin_route_sweep`'s minimal app: the production
    app's tenant middleware opens its own connection outside dependency
    injection and cannot run against SQLite. Both DB dependencies are overridden
    to the one test session, since this surface uses the platform session while
    the fixtures write through the same connection.
    """
    app = FastAPI()
    app.include_router(platform_router, prefix="/platform")
    register_error_handlers(app)
    # FastAPI keys `dependency_overrides` by callable IDENTITY, and
    # `dotmac_kernel.deps.get_platform_db` is a thin ADAPTER over
    # `dotmac_kernel.db.get_platform_db`, not a re-export — the two are
    # different objects (`db.get_platform_db is not deps.get_platform_db`).
    # The platform routers depend on the `deps` adapter, so overriding only the
    # `db` original silently misses and the request reaches the real engine.
    # Both are registered so this fixture keeps working whichever seam a route
    # is written against.
    app.dependency_overrides[get_platform_db] = lambda: db
    app.dependency_overrides[deps_get_platform_db] = lambda: db
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[deps_get_db] = lambda: db
    return TestClient(app, follow_redirects=False)


def _session_cookie(db, admin: PlatformAdmin) -> str:
    token, expires_at = platform_auth.issue_platform_token(admin.id)
    db.add(
        PlatformSession(
            admin_id=admin.id, token_hash=hash_token(token), expires_at=expires_at
        )
    )
    db.flush()
    return token


# ── Plane separation ────────────────────────────────────────────────────────


def test_no_cookie_redirects_to_the_platform_login(client) -> None:
    response = client.get("/platform", headers={"Host": _HOST})
    assert response.status_code == 302
    assert response.headers["location"].startswith("/platform/login")


def test_a_tenant_session_cookie_buys_nothing_here(client, db, party_row) -> None:
    """The cross-plane property.

    A tenant admin's `access_token` is a real, valid session — for the OTHER
    plane. It is presented here under the platform cookie name, which is the
    strongest form of the attempt, and it must still bounce: the token's
    audience is not one a `PlatformSession` can hold.
    """
    from dotmac_kernel.security import issue_access_token

    tenant_token, _expires = issue_access_token(
        str(party_row.id), tenant_id=str(party_row.tenant_id)
    )
    client.cookies.set(PLATFORM_COOKIE, tenant_token)
    response = client.get("/platform", headers={"Host": _HOST})
    assert response.status_code == 302
    assert response.headers["location"].startswith("/platform/login")


def test_the_surface_does_not_exist_off_the_platform_host(client) -> None:
    """404, not 401 — saying "unauthorized" would confirm the surface is there
    for anyone probing a tenant's domain."""
    assert client.get(
        "/platform", headers={"Host": "acme.example.com"}
    ).status_code == (404)
    assert (
        client.get("/platform/login", headers={"Host": "acme.example.com"}).status_code
        == 404
    )


def test_a_platform_admin_reaches_the_inventory(client, db, platform_admin) -> None:
    client.cookies.set(PLATFORM_COOKIE, _session_cookie(db, platform_admin))
    response = client.get("/platform", headers={"Host": _HOST})
    assert response.status_code == 200
    assert "Platform administration" in response.text


# ── Login / logout ──────────────────────────────────────────────────────────


def test_login_rejects_bad_credentials_without_enumerating(
    client, platform_admin
) -> None:
    response = client.post(
        "/platform/login",
        data={"email": platform_admin.email, "password": "wrong"},
        headers={"Host": _HOST},
    )
    assert response.status_code == 200
    assert "Invalid email or password" in response.text
    assert PLATFORM_COOKIE not in response.cookies

    missing = client.post(
        "/platform/login",
        data={"email": "nobody@example.com", "password": "wrong"},
        headers={"Host": _HOST},
    )
    # Byte-identical to the wrong-password case: the form is not an oracle for
    # which operator accounts exist.
    assert missing.status_code == 200
    assert "Invalid email or password" in missing.text


def test_login_sets_the_platform_cookie(client, platform_admin) -> None:
    response = client.post(
        "/platform/login",
        data={"email": platform_admin.email, "password": "platform-password"},
        headers={"Host": _HOST},
    )
    assert response.status_code == 302
    assert PLATFORM_COOKIE in response.cookies


def test_logout_requires_a_session_and_clears_the_cookie(
    client, db, platform_admin
) -> None:
    token = _session_cookie(db, platform_admin)
    client.cookies.set(PLATFORM_COOKIE, token)
    response = client.post("/platform/logout", headers={"Host": _HOST})
    assert response.status_code == 302
    assert response.headers["location"] == "/platform/login"
    session = db.scalars(
        select(PlatformSession).where(PlatformSession.admin_id == platform_admin.id)
    ).one()
    assert session.revoked_at is not None


# ── Feature flag overrides ──────────────────────────────────────────────────


def _authed(client, db, admin) -> TestClient:
    client.cookies.set(PLATFORM_COOKIE, _session_cookie(db, admin))
    return client


def test_setting_a_flag_writes_a_deployment_override(
    client, db, platform_admin
) -> None:
    c = _authed(client, db, platform_admin)
    response = c.post(
        "/platform/flags/template_studio.strict_render",
        data={"action": "set", "value": "off"},
        headers={"Host": _HOST},
    )
    assert response.status_code == 200
    row = db.execute(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.flag_code == "template_studio.strict_render"
        )
    ).scalar_one()
    assert row.tenant_id is None, "a platform operator sets the DEPLOYMENT scope"
    assert row.value is False
    assert row.updated_by == platform_admin.id


def test_the_kill_switch_is_recorded_as_such(client, db, platform_admin) -> None:
    c = _authed(client, db, platform_admin)
    c.post(
        "/platform/flags/template_studio.strict_render",
        data={"action": "kill"},
        headers={"Host": _HOST},
    )
    row = db.execute(select(FeatureFlagOverride)).scalar_one()
    assert row.kill_switch is True
    # Not also a value — a kill switch is its own state, and the evaluator
    # treats it as outranking every override rather than as "value = false".
    assert row.value is None


def test_clearing_removes_the_override(client, db, platform_admin) -> None:
    c = _authed(client, db, platform_admin)
    c.post(
        "/platform/flags/template_studio.strict_render",
        data={"action": "set", "value": "on"},
        headers={"Host": _HOST},
    )
    c.post(
        "/platform/flags/template_studio.strict_render",
        data={"action": "clear"},
        headers={"Host": _HOST},
    )
    assert db.execute(select(FeatureFlagOverride)).first() is None


def test_an_undeclared_flag_cannot_be_overridden(client, db, platform_admin) -> None:
    """An override may only reference a DECLARED flag — the same rule that
    holds for entitlement grants. Otherwise the table accumulates rows for
    flags that no longer exist and nothing notices."""
    from dotmac_kernel.flags import UndeclaredFlagError

    c = _authed(client, db, platform_admin)
    with pytest.raises(UndeclaredFlagError):
        c.post(
            "/platform/flags/ghost.flag",
            data={"action": "set", "value": "on"},
            headers={"Host": _HOST},
        )


# ── Entitlements ────────────────────────────────────────────────────────────
#
# The entitlement WRITE path is proven against real Postgres in
# `tests/test_platform_entitlements.py`, not here: it calls `set_config` to
# establish RLS tenant context on the transaction (the `provision_tenant`
# idiom), and SQLite has no such function. Faking it in the unit lane would
# mean testing a code path no deployment runs — the same reason tenancy
# correctness has always lived in the Postgres canaries.


# ── Sign-in limits per account (same as the tenant staff sign-in) ────────────


def _limit(client, *, per_address=3, wide=6):
    from dotmac_kernel.middleware.rate_limit import AccountAttemptLimit, MemoryStore

    client.app.state.account_attempts = AccountAttemptLimit(
        store=MemoryStore(max_keys=100),
        requests=per_address,
        window_seconds=900,
        wide_requests=wide,
        wide_window_seconds=3600,
    )


def _login(client, email, password):
    return client.post(
        "/platform/login",
        data={"email": email, "password": password},
        headers={"Host": _HOST},
    )


def test_one_operator_account_is_limited_from_one_address(client, platform_admin):
    _limit(client)
    codes = [
        _login(client, platform_admin.email, "wrong").status_code for _ in range(3)
    ]
    assert codes == [200, 200, 200]
    refused = _login(client, platform_admin.email, "platform-password")
    assert refused.status_code == 429
    assert 1 <= int(refused.headers["retry-after"]) <= 900
    # Spelling variants are the same account; a missing account is counted the same.
    assert _login(client, platform_admin.email.upper(), "x").status_code == 429
    for _ in range(3):
        _login(client, "nobody@example.com", "wrong")
    assert _login(client, "nobody@example.com", "wrong").status_code == 429


def test_a_store_that_cannot_count_refuses_the_operator_sign_in(
    client, platform_admin, monkeypatch
):
    _limit(client)

    def broken(*args, **kwargs):
        raise RuntimeError("gone")

    monkeypatch.setattr(client.app.state.account_attempts.store, "hit", broken)
    assert _login(client, platform_admin.email, "platform-password").status_code == 503


def test_the_operator_account_from_any_address_spares_a_known_browser(
    client, db, platform_admin
):
    from dotmac_kernel.middleware.rate_limit import AccountAttemptLimit, MemoryStore

    client.app.state.account_attempts = AccountAttemptLimit(
        store=MemoryStore(max_keys=100),
        requests=1000,
        window_seconds=900,
        wide_requests=5,
        wide_window_seconds=3600,
    )
    owner = _login(client, platform_admin.email, "platform-password")
    assert owner.status_code == 302
    remembered = [c for c in client.cookies.jar if c.name.startswith("dmkb_")]
    assert len(remembered) == 1
    cookie = remembered[0]
    for _ in range(8):  # strangers, other browsers
        stranger = TestClient(client.app, follow_redirects=False)
        _login(stranger, platform_admin.email, "wrong")
    stranger = TestClient(client.app, follow_redirects=False)
    missing = TestClient(client.app, follow_redirects=False)
    right = _login(stranger, platform_admin.email, "platform-password")
    ordinary = _login(missing, "nobody@example.com", "platform-password")
    assert right.status_code == 200 and PLATFORM_COOKIE not in right.cookies
    assert right.text == ordinary.text and "retry-after" not in right.headers
    # The owner's browser still gets in...
    assert _login(client, platform_admin.email, "platform-password").status_code == 302
    # ...until the password changes.
    platform_admin.password_hash = hash_password("new-platform-password")
    db.flush()
    after = _login(client, platform_admin.email, "new-platform-password")
    assert after.status_code == 200 and PLATFORM_COOKIE not in after.cookies
    assert cookie.value  # the old cookie is still held, and no longer opens it


def test_the_operator_api_login_is_limited_per_account(db):
    app = FastAPI()
    app.include_router(platform_auth.platform_auth_router)
    register_error_handlers(app)
    app.dependency_overrides[get_platform_db] = lambda: db
    app.dependency_overrides[deps_get_platform_db] = lambda: db
    api = TestClient(app, follow_redirects=False)
    _limit(api)
    body = {"email": "ops@platform.example.com", "password": "wrong"}
    codes = [
        api.post("/platform/auth/login", json=body, headers={"Host": _HOST}).status_code
        for _ in range(4)
    ]
    assert codes == [401, 401, 401, 429]


def test_the_operator_api_login_has_the_account_wide_limit(db, platform_admin):
    from dotmac_kernel.middleware.rate_limit import AccountAttemptLimit, MemoryStore

    app = FastAPI()
    app.include_router(platform_auth.platform_auth_router)
    register_error_handlers(app)
    app.dependency_overrides[get_platform_db] = lambda: db
    app.dependency_overrides[deps_get_platform_db] = lambda: db
    app.state.account_attempts = AccountAttemptLimit(
        store=MemoryStore(max_keys=100),
        requests=1000,
        window_seconds=900,
        wide_requests=4,
        wide_window_seconds=3600,
    )
    api = TestClient(app, follow_redirects=False)

    def login(email, password):
        return api.post(
            "/platform/auth/login",
            json={"email": email, "password": password},
            headers={"Host": _HOST},
        )

    for _ in range(4):
        assert login(platform_admin.email, "wrong").status_code == 401
    stranger = login(platform_admin.email, "platform-password")
    ordinary = login("nobody@example.com", "platform-password")
    assert stranger.status_code == ordinary.status_code == 401
    assert stranger.json() == ordinary.json()
    assert "retry-after" not in stranger.headers


# ── Health lines about the installation ──────────────────────────────────────


def _declare_health(client, db, monkeypatch) -> list[tuple[object, str, str]]:
    client.health_db = db
    monkeypatch.setattr(settings, "tenancy", "multi")
    monkeypatch.setattr(
        settings,
        "__pydantic_fields_set__",
        {*settings.model_fields_set, "tenancy"},
    )
    marks: list[tuple[object, str, str]] = []

    def mark(context, ref: str, person: str) -> str:
        if ref != "run-1":
            raise LookupError(ref)
        marks.append((context.tenant_id, ref, person))
        return "billing.close_period"

    def section(code: str, value: str, scope: str) -> HealthSection:
        return HealthSection(
            code,
            LocalizedText(code, code),
            lambda context: [HealthLine("line", value, ref="run-1")],
            scope=scope,
            action=HealthAction(LocalizedText("checked", "Checked"), mark),
        )

    manifest = ModuleManifest(
        code="stand_in",
        version="1",
        health_sections=(
            section("stand_in.whole", "shown-to-operator", DEPLOYMENT),
            section("stand_in.own", "organisation-only", ORGANISATION),
        ),
    )
    client.app.state.module_registry = ModuleRegistry((manifest,))
    client.app.state.module_inventory = [SimpleNamespace(code="stand_in", enabled=True)]

    @contextmanager
    def sessions(scope, tenant_id):
        yield client.health_db

    client.app.state.health_sessions = sessions
    return marks


def test_the_operator_sees_the_installation_lines_only(
    client, db, platform_admin, monkeypatch
) -> None:
    _declare_health(client, db, monkeypatch)
    assert (
        client.get("/platform/app-health", headers={"Host": _HOST}).status_code == 302
    )
    client.cookies.set(PLATFORM_COOKIE, _session_cookie(db, platform_admin))

    page = client.get("/platform/app-health", headers={"Host": _HOST})

    assert page.status_code == 200
    assert "shown-to-operator" in page.text and "Checked" in page.text
    assert "organisation-only" not in page.text


def test_the_operator_marks_an_installation_line_and_it_is_recorded(
    client, db, platform_admin, monkeypatch
) -> None:
    marks = _declare_health(client, db, monkeypatch)
    install_audit_actions(AuditActionRegistry.from_manifests(()))
    client.cookies.set(PLATFORM_COOKIE, _session_cookie(db, platform_admin))
    post = functools.partial(
        client.post, "/platform/app-health", headers={"Host": _HOST}
    )

    assert post(data={"section": "stand_in.own", "ref": "run-1"}).status_code == 404
    assert post(data={"section": "stand_in.whole", "ref": "none"}).status_code == 404
    done = post(data={"section": "stand_in.whole", "ref": "run-1"})

    assert done.status_code == 204
    assert marks == [(None, "run-1", str(platform_admin.id))]
    recorded = db.scalars(select(PlatformAuditEvent)).one()
    assert recorded.action == "kernel.health.marked"
    assert recorded.actor_admin_id == platform_admin.id
    assert recorded.details["subject"] == "billing.close_period"


# ── Monitoring values ───────────────────────────────────────────────────────


def _monitoring_page(client, db, platform_admin) -> str:
    client.cookies.set(PLATFORM_COOKIE, _session_cookie(db, platform_admin))
    response = client.get("/platform/monitoring", headers={"Host": _HOST})
    assert response.status_code == 200
    return response.text


def test_the_monitoring_values_need_a_platform_admin(client) -> None:
    response = client.get("/platform/monitoring", headers={"Host": _HOST})
    assert response.status_code == 302


def test_the_monitoring_screen_shows_the_values_in_force(
    client, db, platform_admin
) -> None:
    client.app.state.monitoring_settings = MonitoringSettings(
        service_name="svc-shown", log_level="warning"
    )
    page = _monitoring_page(client, db, platform_admin)
    assert "svc-shown" in page and "WARNING" in page
    assert page.count("Applies after restart") == 38
    assert 'name="log_level"' not in page


def test_the_monitoring_screen_says_when_nothing_is_set_up(
    client, db, platform_admin
) -> None:
    assert "not set up" in _monitoring_page(client, db, platform_admin)
