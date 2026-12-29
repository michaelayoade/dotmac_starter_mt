"""`attach_modules`: module screens in an app that builds its own FastAPI."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace

import pytest
from dotmac_kernel import web_deps
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_db
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import (
    TENANT_COOKIE_AUTHENTICATION,
    require_web_permission,
)
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplatePackage,
    TemplateRef,
    WebFacetMount,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from tests.process_catalogues import restored_process_catalogues

TENANT = SimpleNamespace(id=uuid.uuid4(), slug="alpha", name="Alpha")
PERSON = SignedInPerson(
    id=uuid.uuid4(),
    tenant_id=TENANT.id,
    display_name="Ada",
    email=None,
    audience="staff",
    permissions=frozenset({"probe.read"}),
)


class Source:
    cookie_names = frozenset({"app_session"})

    def identify(self, request, *, tenant, surface, audiences):
        return PERSON if request.cookies.get("app_session") else None

    def sign_in_url(self, request, *, audiences):
        return "/login"


def _module(api_router: APIRouter | None = None, tmp_path=None) -> ModuleManifest:
    web = APIRouter(prefix="/probe")
    guard = require_web_permission("probe.read")

    @web.get("", name="index")
    def index(request: Request, p=Depends(guard)) -> HTMLResponse:
        return HTMLResponse(
            f"{p.display_name}|{request.state.csrf_token}|"
            f"{request.url_for(request.scope['route'].name).path}"
        )

    @web.post("", name="save")
    def save(p=Depends(guard)) -> HTMLResponse:
        return HTMLResponse("saved")

    return ModuleManifest(
        code="probe",
        version="0.1.0",
        permissions=[PermissionSpec("probe.read")],
        api_routers=[api_router] if api_router else [],
        web_surfaces=(
            WebSurfaceContribution(
                code="staff",
                facet="staff_admin",
                routers=(web,),
                templates=TemplatePackage(namespace="probe", root=tmp_path),
                supported_ui_contract_versions=frozenset({1}),
            ),
        ),
    )


def spec(tmp_path, *, module=None, **overrides) -> ProductAssemblySpec:
    (tmp_path / "shell.html").write_text("shell")
    values = {
        "name": "attached",
        "modules": [module or _module(tmp_path=tmp_path)],
        "surface_selection": SELECT_ALL,
        "api_documentation": environment_api_documentation_policy(),
        "ui_contract_version": 1,
        "assembly_template_dir": tmp_path,
        "platform_surface_enabled": False,
        "person_source": Source(),
        "environment": "test",
        "web_facets": (
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("shell.html"),  # nosec B604
                authentication_profile="app",
                accepted_audiences=("staff",),
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        "authentication_profiles": (
            AuthenticationProfileBinding(
                code="app",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="app_session"),
                security_plane=BrowserSecurityPlane.TENANT,
            ),
        ),
    }
    values.update(overrides)
    return ProductAssemblySpec(**values)


@pytest.fixture(autouse=True)
def _no_database(monkeypatch) -> Iterator[None]:
    monkeypatch.setattr(web_deps, "get_request_branding", lambda *a: None)
    monkeypatch.setattr(web_deps, "get_request_display", lambda *a: None)
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda *a: TENANT)
    monkeypatch.setattr(settings, "csrf_secret", "a-test-form-token-secret-" * 2)
    with restored_process_catalogues():
        yield


def host() -> FastAPI:
    """An app with its own form-token check, which exempts exactly /modules."""
    app = FastAPI()

    @app.middleware("http")
    async def own_csrf(request: Request, call_next):
        if request.method == "POST" and not request.url.path.startswith("/modules/"):
            return HTMLResponse("host csrf refused", status_code=418)
        answer = await call_next(request)
        answer.set_cookie("csrf_token", "host-own-random-token")
        return answer

    app.add_api_route("/home", lambda: "home")
    return app


def open_page(client: TestClient) -> str:
    answer = client.get("/modules/admin/probe")
    assert answer.status_code == 200, answer.text
    name, token, path = answer.text.split("|")
    assert (name, path) == ("Ada", "/modules/admin/probe")
    return token


def test_a_plain_app_opens_a_page_posts_a_form_and_refuses_without_token(
    tmp_path,
) -> None:
    app = host()
    modules = attach_modules(app, spec(tmp_path))
    modules.dependency_overrides[get_db] = lambda: None
    client = TestClient(app, follow_redirects=False)
    client.cookies.set("app_session", "s")
    token = open_page(client)
    assert client.cookies["modules_csrf_token"] == token
    assert client.cookies["csrf_token"] == "host-own-random-token"
    ok = client.post("/modules/admin/probe", data={"csrf_token": token})
    assert (ok.status_code, ok.text) == (200, "saved")
    assert client.post("/modules/admin/probe").status_code == 403
    stolen = client.post(
        "/modules/admin/probe", data={"csrf_token": "host-own-random-token"}
    )
    assert stolen.status_code == 403
    # The token is bound to the app's session cookie, named by the profile.
    client.cookies.set("app_session", "other")
    assert (
        client.post("/modules/admin/probe", data={"csrf_token": token}).status_code
        == 403
    )
    assert client.get("/home").json() == "home"
    assert client.get("/modules/health").status_code == 404


def test_signed_out_goes_to_the_apps_sign_in(tmp_path) -> None:
    app = host()
    attach_modules(app, spec(tmp_path)).dependency_overrides[get_db] = lambda: None
    answer = TestClient(app, follow_redirects=False).get("/modules/admin/probe")
    assert answer.status_code == 302
    assert answer.headers["location"] == "/login?next=%2Fmodules%2Fadmin%2Fprobe"


def test_static_files_are_served_under_the_prefix_and_linked_there(tmp_path) -> None:
    app = host()
    modules = attach_modules(app, spec(tmp_path))
    from dotmac_kernel.templating import templates

    link = templates.env.from_string(
        "{{ static_asset_url('/static/js/csrf.js') }}"
    ).render(request=SimpleNamespace(scope={"app": modules}))
    assert link.startswith("/modules/static/js/csrf.js?v=")
    assert TestClient(app).get(link).status_code == 200


def test_startup_runs_inside_the_hosts_lifespan(tmp_path) -> None:
    ran: list[str] = []
    app = host()
    attach_modules(
        app,
        spec(tmp_path, startup_hooks=(lambda: ran.append("modules"),)),
    )
    assert ran == []
    with TestClient(app):
        assert ran == ["modules"]


def test_routes_added_under_the_prefix_later_stop_the_start(tmp_path) -> None:
    app = host()
    attach_modules(app, spec(tmp_path))
    app.add_api_route("/modules/sneaky", lambda: 1)
    with pytest.raises(RuntimeError, match="after attaching"):
        with TestClient(app):
            pass


@pytest.mark.parametrize("path", ["/modules/x", "/{a}/{b}/{c}", "/{p:path}"])
def test_an_app_already_serving_the_prefix_is_refused(tmp_path, path) -> None:
    app = host()
    app.add_api_route(path, lambda: 1)
    with pytest.raises(ValueError, match="already serves"):
        attach_modules(app, spec(tmp_path))


@pytest.mark.parametrize(
    "arguments, overrides, message",
    [
        ({"csrf_cookie_name": "csrf_token"}, {}, "own form-token cookie"),
        ({"prefix": "/"}, {}, "fixed path"),
        ({}, {"platform_surface_enabled": True}, "platform surface"),
        ({}, {"public_route_paths": frozenset({"/p"})}, "public_route_paths"),
    ],
)
def test_unsafe_attachments_are_refused(tmp_path, arguments, overrides, message):
    with pytest.raises(ValueError, match=message):
        attach_modules(host(), spec(tmp_path, **overrides), **arguments)


def test_a_changing_route_without_any_check_stops_the_start(tmp_path) -> None:
    open_router = APIRouter(prefix="/open")
    open_router.add_api_route("/thing", lambda: 1, methods=["POST"])
    with pytest.raises(ValueError, match="POST /open/thing"):
        attach_modules(
            host(),
            spec(tmp_path, module=_module(open_router, tmp_path=tmp_path)),
        )


def test_a_second_way_to_sign_in_is_refused(tmp_path) -> None:
    class Other:
        transport = TENANT_COOKIE_AUTHENTICATION.transport
        dependency = staticmethod(lambda: None)

    profile = AuthenticationProfileBinding(
        code="app",
        provider=Other(),
        session=BrowserSessionPolicy(cookie_name="app_session"),
        security_plane=BrowserSecurityPlane.TENANT,
    )
    with pytest.raises(ValueError, match="second way to sign in"):
        attach_modules(host(), spec(tmp_path, authentication_profiles=(profile,)))


def test_the_attached_facet_refuses_another_audience(tmp_path) -> None:
    class Customer(Source):
        def identify(self, request, *, tenant, surface, audiences):
            return replace(PERSON, audience="customer")

    app = host()
    attach_modules(app, spec(tmp_path, person_source=Customer())).dependency_overrides[
        get_db
    ] = lambda: None
    client = TestClient(app, follow_redirects=False)
    client.cookies.set("app_session", "s")
    assert client.get("/modules/admin/probe").status_code == 403
