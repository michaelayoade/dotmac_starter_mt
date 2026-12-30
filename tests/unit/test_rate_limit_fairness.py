"""One person's page files, or an office behind one address, must not be refused.

Needs no database.
"""

from __future__ import annotations

import re
import uuid
from types import SimpleNamespace

import dotmac_ui
import pytest
from dotmac_kernel import ProductAssemblySpec, create_app
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.security import issue_access_token
from dotmac_kernel.templating import static_asset_url
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSessionPolicy,
)
from fastapi.testclient import TestClient

TENANT = uuid.uuid4()
COOKIE = "access_token"
PACKAGE_FILE = "/static/dotmac-ui/js/quick-view.js"


@pytest.fixture
def settings(monkeypatch):
    from dotmac_kernel import app_factory

    s = app_factory.settings
    monkeypatch.setattr(s, "rate_limit_enabled", True)
    monkeypatch.setattr(s, "rate_limit_requests", 120)
    monkeypatch.setattr(s, "trusted_hosts", "")
    monkeypatch.setattr(
        TenantResolverMiddleware, "_resolve", lambda *_: SimpleNamespace(id=TENANT)
    )
    monkeypatch.setattr(TenantResolverMiddleware, "_allow", lambda _, tenant: tenant)
    return s


def _app():
    app = create_app(
        ProductAssemblySpec(
            api_documentation=api_documentation_policy("development"),
            name="limiter-probe",
            packaged_static_dirs=(dotmac_ui.static_dir(),),
            stylesheets=(dotmac_ui.stylesheet_url(),),
            authentication_profiles=(
                AuthenticationProfileBinding(
                    code="staff",
                    provider=TENANT_COOKIE_AUTHENTICATION,
                    session=BrowserSessionPolicy(cookie_name=COOKIE),
                ),
            ),
        )
    )

    @app.get("/probe/{item}")
    def probe(item: str) -> dict[str, str]:
        return {"item": item}

    @app.post("/sign-in")
    def sign_in() -> dict[str, str]:
        return {}

    return app


@pytest.fixture
def client(settings):
    return TestClient(_app(), base_url="http://t.localhost")


def _cookie(person: uuid.UUID, tenant: uuid.UUID = TENANT) -> dict[str, str]:
    return {"Cookie": f"{COOKIE}={issue_access_token(person, tenant)[0]}"}


def _codes(client, path, times, **kw) -> list[int]:
    return [client.get(path, **kw).status_code for _ in range(times)]


# -- 2. files ---------------------------------------------------------------


def test_an_office_loading_its_page_files_is_never_refused(client):
    """30 people, 12 files each, one address, one minute."""
    assert set(_codes(client, PACKAGE_FILE, 30 * 12)) == {200}


def test_files_do_not_spend_the_page_budget_and_still_have_one(client, settings):
    _codes(client, PACKAGE_FILE, 150)
    assert client.get("/probe/1").status_code == 200
    settings.rate_limit_static_requests = 5
    small = TestClient(_app(), base_url="http://t.localhost")
    assert _codes(small, PACKAGE_FILE, 7) == [200] * 5 + [429] * 2
    assert small.get("/probe/1").status_code == 200


def test_a_path_that_only_looks_static_uses_the_page_budget(client):
    assert 429 in _codes(client, "/staticfoo/x", 125)
    assert client.get("/static/../probe/1").status_code in {200, 404}


# -- 4. people and addresses ------------------------------------------------


def test_thirty_signed_in_people_behind_one_address_do_not_share_a_budget(client):
    for _ in range(30):
        who = _cookie(uuid.uuid4())
        assert set(_codes(client, "/probe/1", 20, headers=who)) == {200}


def test_one_person_is_limited_across_all_their_sessions(client, settings):
    person = uuid.uuid4()
    limit = settings.rate_limit_person_requests
    first, second = _cookie(person), _cookie(person)
    assert set(_codes(client, "/probe/1", limit // 2, headers=first)) == {200}
    assert 429 in _codes(client, "/probe/1", limit // 2 + 5, headers=second)


@pytest.mark.parametrize("kind", ["none", "garbage", "forged", "other-tenant"])
def test_without_a_valid_session_the_address_is_counted(client, kind):
    def header(i: int) -> dict[str, str]:
        if kind == "none":
            return {}
        if kind == "garbage":
            return {"Cookie": f"{COOKIE}=x{i}.y.z"}
        if kind == "forged":
            token = issue_access_token(uuid.uuid4(), TENANT)[0]
            return {"Cookie": f"{COOKIE}={token.rsplit('.', 1)[0]}.AAAA"}
        return _cookie(uuid.uuid4(), uuid.uuid4())

    codes = [client.get("/probe/1", headers=header(i)).status_code for i in range(125)]
    assert codes == [200] * 120 + [429] * 5


def test_signing_in_is_counted_by_address_even_with_a_valid_session(
    settings, monkeypatch
):
    monkeypatch.setattr(settings, "anonymous_rate_limit_routes", "POST /sign-in")
    monkeypatch.setattr(settings, "anonymous_rate_limit_store", "memory")
    client = TestClient(_app(), base_url="http://t.localhost")
    codes = [
        client.post("/sign-in", headers=_cookie(uuid.uuid4())).status_code
        for _ in range(12)
    ]
    assert codes == [200] * 10 + [429] * 2


# -- 3. versions and caching ------------------------------------------------


@pytest.mark.parametrize(
    "path", [PACKAGE_FILE, "/static/js/htmx.min.js", "/static/js/csrf.js"]
)
def test_a_package_file_has_a_real_version_and_is_kept_for_a_year(client, path):
    url = static_asset_url(path)
    assert re.search(r"\?v=[0-9a-f]{12}$", url), url
    answer = client.get(url)
    assert answer.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "set-cookie" not in answer.headers


def test_the_packaged_stylesheet_link_is_kept_for_a_year(client):
    answer = client.get(dotmac_ui.stylesheet_url())
    assert "immutable" in answer.headers["cache-control"]


@pytest.mark.parametrize("version", ["missing", "0123456789ab", "", "a"])
def test_another_version_is_never_kept(client, version):
    """A new page asking an old server during a release must not pin old bytes."""
    answer = client.get(f"{PACKAGE_FILE}?v={version}")
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-cache"


def test_a_link_without_a_version_is_kept_for_the_setting(client, settings):
    answer = client.get(PACKAGE_FILE)
    assert answer.headers["cache-control"] == "public, max-age=3600"
    settings.static_unversioned_max_age_seconds = 60
    other = TestClient(_app(), base_url="http://t.localhost")
    assert other.get(PACKAGE_FILE).headers["cache-control"] == "public, max-age=60"


def test_the_version_follows_the_bytes_of_the_file(tmp_path):
    from dotmac_kernel.templating import file_version

    file = tmp_path / "a.js"
    file.write_text("one")
    first = file_version(str(file))
    file.write_text("two!")
    assert file_version(str(file)) != first


# -- 5. sign-in attempts per account ----------------------------------------


def _attempts(limit=3, window=900):
    from dotmac_kernel.middleware.rate_limit import AccountAttemptLimit, MemoryStore

    return AccountAttemptLimit(
        store=MemoryStore(max_keys=100), requests=limit, window_seconds=window
    )


def _request(bound, *, host="203.0.113.1", tenant=TENANT):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_attempts=bound)),
        state=SimpleNamespace(tenant=SimpleNamespace(id=tenant)),
        client=SimpleNamespace(host=host),
    )


def test_an_account_is_counted_per_tenant_address_and_account():
    from dotmac_kernel.middleware.rate_limit import account_attempt_wait

    bound = _attempts(limit=3)
    mine = _request(bound)
    assert [account_attempt_wait(mine, "a@x.test") for _ in range(3)] == [0, 0, 0]
    assert 1 <= account_attempt_wait(mine, "a@x.test") <= 900
    # Counted whether or not the account exists, and per account.
    assert account_attempt_wait(mine, "b@x.test") == 0
    # Another address and another tenant have budgets of their own.
    assert account_attempt_wait(_request(bound, host="198.51.100.2"), "a@x.test") == 0
    assert account_attempt_wait(_request(bound, tenant=uuid.uuid4()), "a@x.test") == 0


def test_no_limit_is_configured_when_nothing_is_bound():
    from dotmac_kernel.middleware.rate_limit import account_attempt_wait

    assert account_attempt_wait(_request(None), "a@x.test") == 0


def test_a_store_that_cannot_count_raises_instead_of_letting_the_attempt_through():
    from dotmac_kernel.middleware.rate_limit import (
        AccountAttemptUnavailable,
        account_attempt_wait,
    )

    class Broken:
        def hit(self, *args, **kwargs):
            raise RuntimeError("gone")

    bound = _attempts()
    object.__setattr__(bound, "store", Broken())
    with pytest.raises(AccountAttemptUnavailable):
        account_attempt_wait(_request(bound), "a@x.test")


def test_the_account_limit_is_a_setting_with_its_defaults(settings):
    assert settings.anonymous_rate_limit_account_requests == 10
    assert settings.anonymous_rate_limit_account_window_seconds == 900
    assert settings.anonymous_rate_limit_requests == 10
    assert settings.anonymous_rate_limit_window_seconds == 60
