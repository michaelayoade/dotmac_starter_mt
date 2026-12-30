"""Security-baseline unit tests (control-plane security Task 5).

Covers: Argon2id storage with legacy-PBKDF2 verify + upgrade-on-login,
constant-work login miss paths, security headers on every response class,
and the bounded rate-limit store contract.
"""

from __future__ import annotations

import base64
import hashlib
import secrets

import pytest
from dotmac_kernel import security
from dotmac_kernel.middleware.rate_limit import MemoryStore, RateLimitMiddleware
from dotmac_kernel.middleware.security_headers import (
    _STRICT_CSP,
    SecurityHeadersMiddleware,
    compose_content_security_policy,
)
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant, UserCredential
from dotmac_kernel.web_surfaces import BrowserSecurityRequirement
from dotmac_staff_workspace.signin import service as auth_service
from fastapi import FastAPI
from fastapi.testclient import TestClient

_TIGHTER_CSP = _STRICT_CSP.replace(
    "img-src 'self' data: https:", "img-src 'self' data:"
)


def _legacy_pbkdf2_hash(password: str) -> str:
    """The exact pre-Task-5 stdlib format, reproduced for upgrade tests."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, security.PBKDF2_ITERATIONS
    )
    return (
        f"pbkdf2_sha256${security.PBKDF2_ITERATIONS}"
        f"${base64.urlsafe_b64encode(salt).decode()}"
        f"${base64.urlsafe_b64encode(digest).decode()}"
    )


class TestPasswordStorage:
    def test_new_hashes_are_argon2id(self):
        h = security.hash_password("hunter2hunter2")
        assert h.startswith("$argon2id$")
        assert security.verify_password("hunter2hunter2", h)
        assert not security.verify_password("wrong", h)

    def test_legacy_pbkdf2_still_verifies_and_wants_rehash(self):
        legacy = _legacy_pbkdf2_hash("old-password-123")
        assert security.verify_password("old-password-123", legacy)
        assert not security.verify_password("wrong", legacy)
        assert security.password_needs_rehash(legacy)
        assert not security.password_needs_rehash(
            security.hash_password("old-password-123")
        )

    def test_unknown_scheme_verifies_false(self):
        assert not security.verify_password("x", "bcrypt$whatever")
        assert not security.verify_password("x", "")


@pytest.fixture
def tenant_with_legacy_credential(db):
    tenant = Tenant(slug="argon", name="Argon Tenant")
    db.add(tenant)
    db.flush()
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name="Legacy User",
        email="legacy@argon.example.com",
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Legacy", last_name="User"))
    credential = UserCredential(
        tenant_id=tenant.id,
        party_id=party.id,
        password_hash=_legacy_pbkdf2_hash("legacy-password-123"),
    )
    db.add(credential)
    db.flush()
    return tenant, credential


class TestLoginHardening:
    def test_legacy_hash_upgrades_on_successful_login(
        self, db, tenant_with_legacy_credential
    ):
        tenant, credential = tenant_with_legacy_credential
        token = auth_service.api_sign_in(
            db, tenant, "legacy@argon.example.com", "legacy-password-123"
        )
        assert token
        assert credential.password_hash.startswith("$argon2id$")
        # ... and the upgraded hash still verifies the same password.
        assert security.verify_password("legacy-password-123", credential.password_hash)

    def test_wrong_password_does_not_upgrade(self, db, tenant_with_legacy_credential):
        from dotmac_kernel.exceptions import UnauthorizedError

        tenant, credential = tenant_with_legacy_credential
        with pytest.raises(UnauthorizedError):
            auth_service.api_sign_in(db, tenant, "legacy@argon.example.com", "wrong")
        assert credential.password_hash.startswith("pbkdf2_sha256$")

    def test_unknown_email_burns_a_dummy_verification(self, db, monkeypatch):
        """Constant-work: the miss path must run exactly one verify, against
        a dummy hash (asserted via counter, not wall-clock)."""
        from dotmac_kernel import credential_lifecycle
        from dotmac_kernel.exceptions import UnauthorizedError

        tenant = Tenant(slug="cw", name="Constant Work")
        db.add(tenant)
        db.flush()

        calls: list[str] = []
        real_verify = credential_lifecycle.verify_password

        def counting_verify(password: str, password_hash: str) -> bool:
            calls.append(password_hash)
            return real_verify(password, password_hash)

        monkeypatch.setattr(credential_lifecycle, "verify_password", counting_verify)
        with pytest.raises(UnauthorizedError):
            auth_service.api_sign_in(db, tenant, "nobody@cw.example.com", "whatever")
        assert len(calls) == 1 and calls[0].startswith("$argon2id$")


def _headers_app(**mw_kwargs) -> TestClient:
    from fastapi import HTTPException

    app = FastAPI()

    @app.get("/ok")
    def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/handled-500")
    def handled_500() -> None:
        # A RAISED-BUT-HANDLED server error (ExceptionMiddleware runs INSIDE
        # user middleware, so the response passes back through it). An
        # UNHANDLED exception is different: Starlette's ServerErrorMiddleware
        # sits OUTSIDE all user middleware, so that last-resort 500 cannot
        # carry these headers — documented in the middleware's docstring.
        raise HTTPException(status_code=500, detail="handled")

    app.add_middleware(SecurityHeadersMiddleware, **mw_kwargs)
    # Build the stack EAGERLY. Starlette instantiates middleware lazily, on the
    # first request, so `SecurityHeadersMiddleware.__init__` — and the CSP
    # override validation it performs — would otherwise run inside the
    # TestClient transport, where `raise_server_exceptions=False` catches the
    # `ValueError` and converts it into a synthetic bare 500. A
    # `pytest.raises` around the request then reports DID NOT RAISE and the CSP
    # guard looks absent when it is working correctly.
    #
    # The flag stays because `test_headers_on_success_and_404_and_handled_500`
    # needs it. `build_middleware_stack()` does not assign
    # `self.middleware_stack`, so Starlette still rebuilds on first call and
    # nothing else about these tests changes.
    #
    # This mirrors production: `create_app` validates the override at BOOT
    # (`app_factory`), not per request, so a construction-time contract belongs
    # asserted at construction time.
    app.build_middleware_stack()
    return TestClient(app, raise_server_exceptions=False)


class TestSecurityHeaders:
    def test_headers_on_success_and_404_and_handled_500(self):
        client = _headers_app()
        for path, status in (("/ok", 200), ("/missing", 404), ("/handled-500", 500)):
            resp = client.get(path)
            assert resp.status_code == status
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert resp.headers["x-frame-options"] == "DENY"
            assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            assert "camera=()" in resp.headers["permissions-policy"]
            assert resp.headers["content-security-policy"] == _STRICT_CSP

    def test_hsts_only_on_secure_requests(self):
        client = _headers_app()
        plain = client.get("/ok")
        assert "strict-transport-security" not in plain.headers
        forwarded = client.get("/ok", headers={"x-forwarded-proto": "https"})
        assert "strict-transport-security" in forwarded.headers

    def test_csp_override_and_disable(self):
        client = _headers_app(
            content_security_policy=_TIGHTER_CSP,
            cross_origin_opener_policy="same-origin",
            cross_origin_resource_policy="same-origin",
        )
        headers = client.get("/ok").headers
        assert headers["content-security-policy"] == _TIGHTER_CSP
        assert headers["cross-origin-opener-policy"] == "same-origin"
        assert headers["cross-origin-resource-policy"] == "same-origin"
        off = _headers_app(enabled=False)
        assert "content-security-policy" not in off.get("/ok").headers

    def test_strict_csp_has_no_external_origins(self):
        """Fonts are vendored (no-CDN standard) — the computed CSP must not
        reference any external host."""
        assert "googleapis" not in _STRICT_CSP
        assert "gstatic" not in _STRICT_CSP
        assert "http://" not in _STRICT_CSP
        # https: appears ONLY as the img-src scheme source for tenant logos.
        assert _STRICT_CSP.count("https:") == 1
        assert "img-src 'self' data: https:" in _STRICT_CSP
        assert "'unsafe-eval'" not in _STRICT_CSP
        assert "'unsafe-inline'" not in _STRICT_CSP.split("style-src", 1)[0]

    def test_typed_capabilities_compose_only_closed_security_requirements(self):
        policy = compose_content_security_policy(
            (
                BrowserSecurityRequirement.WORKER_BLOB,
                BrowserSecurityRequirement.WORKER_SELF,
                BrowserSecurityRequirement.WORKER_BLOB,
            )
        )

        assert policy.endswith("worker-src blob: 'self'")
        assert "unsafe" not in policy.split("worker-src", 1)[1]
        assert "http:" not in policy.split("worker-src", 1)[1]

    def test_raw_csp_cannot_replace_active_typed_requirements(self):
        with pytest.raises(ValueError, match="raw CSP override"):
            _headers_app(
                content_security_policy="default-src 'none'",
                browser_security_requirements=(BrowserSecurityRequirement.WORKER_SELF,),
            ).get("/ok")

    def test_raw_csp_cannot_weaken_the_baseline_without_typed_requirements(self):
        weakened = _STRICT_CSP.replace(
            "script-src 'self'", "script-src 'self' 'unsafe-eval' *"
        )
        with pytest.raises(ValueError, match="weaken.*baseline"):
            _headers_app(
                content_security_policy=weakened,
            ).get("/ok")

    def test_raw_csp_must_retain_every_baseline_directive(self):
        with pytest.raises(ValueError, match="missing required directives"):
            _headers_app(content_security_policy="default-src 'none'").get("/ok")


class TestBoundedRateLimitStore:
    def test_window_counting_and_retry_after(self):
        store = MemoryStore(max_keys=10)
        for i in range(3):
            count, retry = store.hit("k", float(i), window_seconds=60, limit=3)
            assert retry == 0 and count == i + 1
        count, retry = store.hit("k", 3.0, window_seconds=60, limit=3)
        assert retry >= 1  # rejected
        # Outside the window the key resets.
        count, retry = store.hit("k", 100.0, window_seconds=60, limit=3)
        assert retry == 0 and count == 1

    def test_lru_cap_bounds_memory(self):
        store = MemoryStore(max_keys=5)
        for i in range(50):
            store.hit(f"key-{i}", float(i), window_seconds=60, limit=10)
        assert len(store._hits) == 5
        # Oldest keys were evicted, newest survive.
        assert "key-49" in store._hits and "key-0" not in store._hits

    def test_key_uses_route_template_not_raw_path(self):
        app = FastAPI()
        captured: list[str] = []

        class CapturingStore(MemoryStore):
            def hit(self, key, now, *, window_seconds, limit):
                captured.append(key)
                return super().hit(key, now, window_seconds=window_seconds, limit=limit)

        @app.get("/things/{thing_id}")
        def get_thing(thing_id: str) -> dict[str, str]:
            return {"id": thing_id}

        app.add_middleware(RateLimitMiddleware, store=CapturingStore())
        client = TestClient(app)
        client.get("/things/abc")
        client.get("/things/def")
        templates = {k.rsplit(":", 1)[-1] for k in captured}
        assert templates == {"/things/{thing_id}"}

        captured.clear()
        client.get("/no-such-route/1")
        client.get("/no-such-route/2" + "x" * 200)
        for key in captured:
            assert "unmatched:" in key  # bounded hash bucket, never raw path


def test_nosniff_is_sent_once_when_the_response_already_carries_it() -> None:
    from fastapi import FastAPI, Response
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/picture")
    def picture() -> Response:
        return Response(b"x", headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/plain")
    def plain() -> Response:
        return Response(b"x")

    app.add_middleware(SecurityHeadersMiddleware)
    client = TestClient(app)
    assert client.get("/picture").headers["x-content-type-options"] == "nosniff"
    assert client.get("/plain").headers["x-content-type-options"] == "nosniff"
