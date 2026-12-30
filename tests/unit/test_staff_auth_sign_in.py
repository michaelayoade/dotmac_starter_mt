"""Staff sign-in, sign-out and landing, composed as the staff facet does it.

`dotmac-staff-workspace` mounted by the kernel's surface composition with CSRF
enforced, over the in-memory SQLite `db` fixture, beside the reference
dashboard router. Tenant isolation is proven on PostgreSQL by
`tests/test_web_auth_isolation.py`; rate limits and locking by the package's
own tests.
"""

from __future__ import annotations

import re
from collections.abc import Generator

import pytest
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.security import hash_password
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION, safe_next_url
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
    WebSurfaceRegistry,
)

# Import for the side effect: registers branding/ui_branding into the
# resolver registry (`load_branding` calls `resolve_value` against it).
from dotmac_settings_admin import specs as _settings_spec  # noqa: F401
from dotmac_staff_workspace import module as staff_workspace_module
from dotmac_staff_workspace.signin.web import template_dir
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.assembly import assembly
from app.features.web.feature import feature as web_feature
from app.features.web.web import router as web_router
from tests.ui_branding_spec import ui_branding_spec  # noqa: F401

pytestmark = pytest.mark.usefixtures("ui_branding_spec")

PASSWORD = "correct horse battery staple"


@pytest.fixture()
def provisioned_admin(db: Session, tenant_row: Tenant) -> dict:
    """A provisioned admin — party + person + credential + "admin" role
    grant, built directly on core models. Registration no longer grants any
    role (control-plane security Task 2: admins are provisioned, not
    registered), so this is the SQLite mirror of
    `tests/conftest.py::provision_owner`.
    """
    party = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Admin User",
        email="admin@example.com",
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Admin", last_name="User"))
    db.add(
        UserCredential(
            tenant_id=tenant_row.id,
            party_id=party.id,
            password_hash=hash_password(PASSWORD),
        )
    )
    role = Role(tenant_id=tenant_row.id, slug="admin", name="Admin")
    db.add(role)
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant_row.id, party_id=party.id, role_id=role.id))
    db.commit()
    return {"email": party.email, "party_id": party.id}


@pytest.fixture()
def non_admin_party(db: Session, tenant_row: Tenant) -> Party:
    party = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Second User",
        email="second@example.com",
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Second", last_name="User"))
    db.flush()
    return party


@pytest.fixture()
def web_client(db: Session, tenant_row: Tenant) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware,
        enabled=True,
        secret="staff-sign-in-test-csrf-not-a-deployment-secret",
    )
    manifests = (
        ModuleManifest(
            code="portal_access",
            version="1",
            permissions=(PermissionSpec("web.portal.staff.access"),),
        ),
        ModuleManifest(
            code="web",
            version="1",
            contract_version=1,
            web_routers=(web_router,),
            nav=web_feature.nav,
        ),
        staff_workspace_module,
    )
    registry = WebSurfaceRegistry(
        manifests=manifests,
        facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("layouts/admin.html"),
                authentication_profile="staff_session",
                admission_permission="web.portal.staff.access",
                navigation_regions=(NavigationRegion("primary"),),
                entry_routes=tuple(
                    WebRouteRef("staff_workspace", "signin", name)
                    for name in ("login_page", "login_submit", "logout")
                ),
                login_route=WebRouteRef("staff_workspace", "signin", "login_page"),
                landing_route=WebRouteRef("web", "legacy", "dashboard"),
                logout_route=WebRouteRef("staff_workspace", "signin", "logout"),
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="staff_session",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="access_token"),
            ),
        ),
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        ui_contract_version=1,
    )
    compose_templates(
        assembly_dir=assembly.assembly_template_dir,
        packaged_dirs=assembly.packaged_template_dirs,
        namespaced_dirs={"staff_auth": template_dir()},
    )
    mount_web_surfaces(
        app, registry=registry, enabled_modules=frozenset(m.code for m in manifests)
    )

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant_row
        return await call_next(request)

    def _override_get_db() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    return TestClient(app, raise_server_exceptions=False)


def _post(client: TestClient, path: str, data: dict | None = None, **kwargs):
    """A form post carrying the CSRF proof the sign-in page renders."""
    page = client.get("/admin/login")
    proof = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert proof, page.text
    return client.post(
        path, data={**(data or {}), "csrf_token": proof.group(1)}, **kwargs
    )


def _sign_in(client: TestClient, email: str, password: str = PASSWORD, **extra):
    return _post(
        client,
        "/admin/login",
        {"username": email, "password": password, **extra},
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# _safe_next_url matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/ok", "/ok"),
        ("/ok?x=1", "/ok?x=1"),
        ("//evil.example.com", "/admin"),
        ("http://evil.example.com", "/admin"),
        ("https://evil.example.com/admin", "/admin"),
        ("/x?u=http://evil.example.com", "/admin"),
        ("", "/admin"),
        (None, "/admin"),
    ],
)
def test_safe_next_url(raw, expected) -> None:
    assert safe_next_url(raw) == expected


def test_safe_next_url_can_be_confined_to_one_facet() -> None:
    assert (
        safe_next_url(
            "/staff/templates?draft=1",
            default="/staff",
            allowed_prefix="/staff",
        )
        == "/staff/templates?draft=1"
    )
    assert (
        safe_next_url(
            "/platform",
            default="/staff",
            allowed_prefix="/staff",
        )
        == "/staff"
    )


# ---------------------------------------------------------------------------
# GET /admin/login — unguarded, always 200
# ---------------------------------------------------------------------------


def test_login_page_renders_200(web_client: TestClient) -> None:
    resp = web_client.get("/admin/login")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert 'name="username"' in resp.text
    assert 'name="password"' in resp.text
    assert 'name="next"' in resp.text


def test_login_page_sanitizes_next_query_param(web_client: TestClient) -> None:
    resp = web_client.get("/admin/login?next=http://evil.example.com")
    assert resp.status_code == 200
    assert 'value="/admin"' in resp.text
    assert "evil.example.com" not in resp.text


# ---------------------------------------------------------------------------
# POST /admin/login
# ---------------------------------------------------------------------------


def test_post_bad_credentials_rerenders_200_no_cookie(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    resp = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": "wrong-password"},
    )
    assert resp.status_code == 200
    assert "Invalid e-mail or password" in resp.text
    assert "access_token" not in resp.cookies


def test_post_missing_fields_rerenders_200_with_error(web_client: TestClient) -> None:
    resp = _post(web_client, "/admin/login", data={"username": "", "password": ""})
    assert resp.status_code == 200
    assert "required" in resp.text.lower()
    assert "access_token" not in resp.cookies


def test_post_good_credentials_redirects_and_sets_cookie(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    resp = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": PASSWORD},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"
    set_cookie = resp.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "samesite=lax" in set_cookie.lower()
    # Plain http TestClient request -> not secure -> no Secure flag.
    assert "Secure" not in set_cookie


def test_post_good_credentials_honors_safe_next(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    resp = _post(
        web_client,
        "/admin/login",
        data={
            "username": provisioned_admin["email"],
            "password": PASSWORD,
            "next": "/admin/parties",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/parties"


def test_post_good_credentials_rejects_unsafe_next(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    resp = _post(
        web_client,
        "/admin/login",
        data={
            "username": provisioned_admin["email"],
            "password": PASSWORD,
            "next": "http://evil.example.com",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"


PLANTED_NEXT = [
    "/\t/evil.test",
    "/\n/evil.test",
    "/\r/evil.test",
    "/%09/evil.test",
    "/%5Cevil.test",
    "/%2F%2Fevil.test",
    "/%252F%252Fevil.test",
    "/\\evil.test",
    "//evil.test",
]


@pytest.mark.parametrize("planted", [*PLANTED_NEXT, "/admin/parties?q=a b"])
def test_a_planted_next_falls_back_to_the_landing_path(
    web_client: TestClient, provisioned_admin: dict, planted: str
) -> None:
    resp = _sign_in(web_client, provisioned_admin["email"], next=planted)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin"


# ---------------------------------------------------------------------------
# GET /admin — guarded dashboard
# ---------------------------------------------------------------------------


def test_dashboard_without_cookie_redirects_to_login(web_client: TestClient) -> None:
    resp = web_client.get("/admin", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/admin/login?next=")


def test_the_whole_round_trip_keeps_path_and_query(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    """Signed out on a filtered address: sign in lands on the same address, query
    included, encoded once (a filter with a space is not turned into "Home")."""
    import html
    from urllib.parse import parse_qs, urlsplit

    wanted = "/admin?q=luma%20marblewick&page=2"
    first = web_client.get(wanted, follow_redirects=False)
    assert first.status_code == 302
    to_login = urlsplit(first.headers["location"])
    assert to_login.path == "/admin/login"
    # encoded once: the whole address is one value, its own "%20" encoded again
    assert (
        "next=%2Fadmin%3Fq%3Dluma%2520marblewick%26page%3D2"
        in first.headers["location"]
    )
    assert parse_qs(to_login.query)["next"] == [wanted]
    page = web_client.get(first.headers["location"])
    hidden = re.search(r'name="next" value="([^"]*)"', page.text)
    assert hidden and html.unescape(hidden.group(1)) == wanted
    done = _post(
        web_client,
        "/admin/login",
        data={
            "username": provisioned_admin["email"],
            "password": PASSWORD,
            "next": html.unescape(hidden.group(1)),
        },
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"] == "/admin?q=luma%20marblewick&page=2"


@pytest.mark.parametrize(
    "target",
    ["/admin?next=//evil.test", "/admin?u=http%3A%2F%2Fevil.test", "/admin?q=%09x"],
)
def test_a_signed_out_query_never_sends_the_person_off_the_site(
    web_client: TestClient, target: str
) -> None:
    first = web_client.get(target, follow_redirects=False)
    assert first.status_code == 302
    assert first.headers["location"].startswith("/admin/login?next=")
    assert "evil.test" not in first.headers["location"].split("next=", 1)[0]


def test_dashboard_with_valid_admin_cookie_renders_200(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    login = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": PASSWORD},
        follow_redirects=False,
    )
    token = login.cookies["access_token"]

    resp = web_client.get("/admin", cookies={"access_token": token})
    assert resp.status_code == 200
    assert "Dashboard" in resp.text
    assert 'aria-current="page"' in resp.text


def test_a_person_without_staff_admission_gets_no_session(
    web_client: TestClient,
    db: Session,
    tenant_row: Tenant,
    non_admin_party: Party,
) -> None:
    db.add(
        UserCredential(
            tenant_id=tenant_row.id,
            party_id=non_admin_party.id,
            password_hash=hash_password(PASSWORD),
        )
    )
    db.commit()

    resp = _sign_in(web_client, "second@example.com")
    assert resp.status_code == 200
    assert "Invalid e-mail or password" in resp.text
    assert "access_token" not in resp.cookies


# ---------------------------------------------------------------------------
# POST /admin/logout
# ---------------------------------------------------------------------------


def test_logout_clears_cookie_and_redirects(
    web_client: TestClient, provisioned_admin: dict
) -> None:
    login = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": PASSWORD},
        follow_redirects=False,
    )
    token = login.cookies["access_token"]

    resp = _post(
        web_client,
        "/admin/logout",
        cookies={"access_token": token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"
    # Pin the htmx redirect header: the topbar's Sign Out is `hx-post`, and a
    # plain Location would leave the page where it was.
    assert resp.headers["hx-redirect"] == "/admin/login"
    set_cookie = resp.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert 'access_token=""' in set_cookie or "Max-Age=0" in set_cookie

    # The revoked session no longer authenticates the dashboard.
    resp2 = web_client.get(
        "/admin", cookies={"access_token": token}, follow_redirects=False
    )
    assert resp2.status_code == 302


def test_logout_without_cookie_still_redirects(web_client: TestClient) -> None:
    resp = _post(web_client, "/admin/logout", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/login"


def test_logout_needs_the_csrf_proof(web_client: TestClient) -> None:
    resp = web_client.post("/admin/logout", follow_redirects=False)
    assert resp.status_code == 403


def test_logout_get_is_removed(web_client: TestClient) -> None:
    """F7's exact vector: `GET /admin/logout` must no longer exist — a
    CSRF-exempt safe method that mutated session state (forced-logout
    CSRF). FastAPI returns 405 for a known path/wrong method, not 404."""
    resp = web_client.get("/admin/logout", follow_redirects=False)
    assert resp.status_code == 405


# ---------------------------------------------------------------------------
# Task 4 / F4: per-request tenant branding shows up portal-wide, not just in
# the branding editor's own preview -- login page (2 call sites, pre-auth)
# and the authenticated dashboard (via `require_web_auth`, call site 1/3).
# Real cross-tenant/Postgres proof lives in
# `tests/test_branding_portal_e2e.py`; these are the fast SQLite-level
# wiring proofs.
# ---------------------------------------------------------------------------


def test_login_page_reflects_tenant_saved_branding(
    web_client: TestClient, db: Session, tenant_row: Tenant
) -> None:
    upsert_by_key(
        db,
        SettingDomain.branding,
        "ui_branding",
        {"name": "Acme Tenant Brand"},
        tenant_id=tenant_row.id,
    )
    db.commit()

    resp = web_client.get("/admin/login")
    assert resp.status_code == 200
    assert "Acme Tenant Brand" in resp.text


def test_login_post_failure_rerender_reflects_tenant_saved_branding(
    web_client: TestClient, db: Session, tenant_row: Tenant, provisioned_admin: dict
) -> None:
    upsert_by_key(
        db,
        SettingDomain.branding,
        "ui_branding",
        {"name": "Acme Tenant Brand"},
        tenant_id=tenant_row.id,
    )
    db.commit()

    resp = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": "wrong-password"},
    )
    assert resp.status_code == 200
    assert "Acme Tenant Brand" in resp.text


def test_dashboard_sidebar_reflects_tenant_saved_branding(
    web_client: TestClient, db: Session, tenant_row: Tenant, provisioned_admin: dict
) -> None:
    upsert_by_key(
        db,
        SettingDomain.branding,
        "ui_branding",
        {"name": "Acme Tenant Brand"},
        tenant_id=tenant_row.id,
    )
    db.commit()

    login = _post(
        web_client,
        "/admin/login",
        data={"username": provisioned_admin["email"], "password": PASSWORD},
        follow_redirects=False,
    )
    token = login.cookies["access_token"]

    resp = web_client.get("/admin", cookies={"access_token": token})
    assert resp.status_code == 200
    assert "Acme Tenant Brand" in resp.text


def test_login_page_uses_static_brand_when_no_tenant_override(
    web_client: TestClient,
) -> None:
    """No `ui_branding` override saved yet -- the login page still shows
    SOMETHING sane (the deployment-static brand), matching the pre-Task-4
    behavior for a tenant that never touched branding."""
    from dotmac_kernel.branding import get_brand

    resp = web_client.get("/admin/login")
    assert resp.status_code == 200
    assert get_brand()["name"] in resp.text
