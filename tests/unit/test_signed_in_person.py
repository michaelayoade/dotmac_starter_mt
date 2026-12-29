"""The signed-in person port (`dotmac_kernel.signed_in`): every safety rule."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel import web_deps
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.deps import (
    authenticate_request,
    authorize_party,
    get_db,
    require_permission,
    require_role,
    require_user_auth,
)
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.security import issue_access_token
from dotmac_kernel.signed_in import SignedInPerson
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

TENANT = SimpleNamespace(id=uuid.uuid4(), slug="alpha", name="Alpha")


def person(**overrides: object) -> SignedInPerson:
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "tenant_id": TENANT.id,
        "display_name": "Ada",
        "email": "ada@example.test",
        "audience": "staff",
        "permissions": frozenset({"probe.read", "probe.write"}),
    }
    values.update(overrides)
    return SignedInPerson(**values)  # type: ignore[arg-type]


class Source:
    cookie_names = frozenset({"app_session"})

    def __init__(self, answer: object = None, *, url: str = "/app/login") -> None:
        self.answer = answer
        self.url = url
        self.surfaces: list[str] = []

    def identify(self, request, *, tenant, surface, audiences):
        self.surfaces.append(surface)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def sign_in_url(self, request, *, audiences):
        return self.url


@pytest.fixture(autouse=True)
def _catalogue(monkeypatch):
    install_permissions(
        PermissionCatalogue(
            [
                ("probe", PermissionSpec("probe.read")),
                ("probe", PermissionSpec("probe.write")),
                ("probe", PermissionSpec("probe.secret", sensitive=True)),
            ]
        )
    )
    monkeypatch.setattr(web_deps, "get_request_branding", lambda *a: None)
    monkeypatch.setattr(web_deps, "get_request_display", lambda *a: None)


def client(source: object, *, bearer: bool = True) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.state.person_source = source
    app.state.api_audiences = frozenset({"staff"})
    app.state.facet_audiences = {
        "staff": frozenset({"staff"}),
        "portal": frozenset({"customer"}),
    }

    @app.middleware("http")
    async def tenant(request: Request, call_next):
        request.state.tenant = TENANT
        return await call_next(request)

    api = require_permission("probe.read")
    web = web_deps.require_web_permission("probe.read")
    app.add_api_route(
        "/api", lambda p=Depends(api): {"id": str(p.id)}, methods=["GET", "POST"]
    )
    app.add_api_route(
        "/web",
        lambda p=Depends(web): {"id": str(p.id)},
        methods=["GET", "POST"],
        name="web:staff:probe",
    )
    app.add_api_route(
        "/secret",
        lambda p=Depends(require_permission("probe.secret")): {},
    )
    app.add_api_route("/role", lambda p=Depends(require_role("admin")): {})
    app.add_api_route(
        "/v1",
        lambda auth=Depends(web_deps.require_web_auth): {"roles": auth["roles"]},
        name="web:staff:v1",
    )
    app.add_api_route("/signed-in", lambda p=Depends(require_user_auth): {})
    app.add_api_route(
        "/signed-in-web",
        lambda p=Depends(web_deps.require_web_party): {},
        name="web:staff:signed-in",
    )
    app.add_api_route(
        "/portal",
        lambda p=Depends(web_deps.require_web_party): {},
        name="web:portal:home",
    )
    app.add_api_route("/stray", lambda p=Depends(web_deps.require_web_party): {})
    app.dependency_overrides[get_db] = lambda: None
    headers = BEARER if bearer else {}
    return TestClient(app, follow_redirects=False, headers=headers)


BEARER = {"Authorization": "Bearer t"}


def test_the_source_opens_api_and_web_routes() -> None:
    who = person()
    source = Source(who)
    c = client(source)
    assert c.get("/api").json() == {"id": str(who.id)}
    assert c.get("/web").json() == {"id": str(who.id)}
    assert source.surfaces == ["api", "web"]


def test_nobody_signed_in_is_401_on_api_and_a_redirect_on_web() -> None:
    c = client(Source(None, url="/app/login?area=admin"))
    assert c.get("/api").status_code == 401
    answer = c.get("/web?x=1")
    assert answer.status_code == 302
    assert answer.headers["location"] == "/app/login?area=admin&next=%2Fweb%3Fx%3D1"


@pytest.mark.parametrize("path", ["/api", "/web"])
@pytest.mark.parametrize("broken", [RuntimeError("token=abc"), object()])
def test_an_error_or_wrong_answer_is_503_and_is_not_quoted(path, broken) -> None:
    answer = client(Source(broken)).get(path)
    assert answer.status_code == 503
    assert "abc" not in answer.text


def test_a_failing_sign_in_address_is_503() -> None:
    assert client(Source(None, url="")).get("/web").status_code == 503


@pytest.mark.parametrize("path", ["/api", "/web"])
def test_a_person_of_another_tenant_is_refused(path) -> None:
    c = client(Source(person(tenant_id=uuid.uuid4())))
    assert c.get(path).status_code == 403


@pytest.mark.parametrize("path", ["/api", "/web"])
def test_a_read_only_person_reads_and_changes_nothing(path) -> None:
    c = client(Source(person(read_only=True)))
    assert c.get(path).status_code == 200
    assert c.post(path, headers=BEARER).status_code == 403


def test_every_api_call_needs_a_bearer_header() -> None:
    source = Source(person())
    c = client(source, bearer=False)
    assert c.get("/api", cookies={"session": "s"}).status_code == 401
    assert c.post("/api", cookies={"session": "s"}).status_code == 401
    # A scheme the browser attaches by itself does not count either.
    assert c.post("/api", headers={"Authorization": "Basic eDp5"}).status_code == 401
    assert source.surfaces == []
    assert c.post("/api", headers=BEARER).status_code == 200


def test_everything_skips_a_sensitive_permission() -> None:
    admin = person(permissions=frozenset(), all_permissions=True)
    c = client(Source(admin))
    assert c.get("/api").status_code == 200
    assert c.get("/secret", headers=BEARER).status_code == 403
    named = person(permissions=frozenset({"probe.secret"}))
    assert client(Source(named)).get("/secret").status_code == 200


def test_a_person_without_the_code_is_refused() -> None:
    assert (
        client(Source(person(permissions=frozenset()))).get("/api").status_code == 403
    )


def test_a_source_person_holds_no_kernel_role() -> None:
    c = client(Source(person(all_permissions=True)))
    assert c.get("/role").status_code == 403
    assert c.get("/v1").json() == {"roles": []}


def test_a_person_is_not_authorized_in_another_tenant() -> None:
    other = SimpleNamespace(id=uuid.uuid4())
    assert not authorize_party(None, tenant=other, party=person(), code="probe.read")


def test_kernel_tokens_are_refused_when_a_source_is_bound() -> None:
    app = FastAPI()
    app.state.person_source = Source(None)
    request = Request({"type": "http", "app": app, "headers": [], "state": {}})
    request.state.tenant = TENANT
    # A genuine, unexpired kernel token. It is refused before any database is
    # asked: the session passed here would fail if it were touched.
    token, _ = issue_access_token(uuid.uuid4(), TENANT.id)
    assert authenticate_request(request, None, token=token) is None


@pytest.mark.parametrize("path", ["/signed-in", "/signed-in-web"])
def test_the_port_itself_refuses_another_tenant(path) -> None:
    """Routes that ask for no permission have no second tenant check behind them."""
    c = client(Source(person(tenant_id=uuid.uuid4())))
    assert c.get(path).status_code == 403


def test_nothing_is_cached_between_requests() -> None:
    source = Source(person())
    c = client(source)
    assert c.get("/api").status_code == 200
    source.answer = None
    assert c.get("/api").status_code == 401


STAFF_ROUTES = ["/api", "/web", "/signed-in", "/signed-in-web"]


@pytest.mark.parametrize("path", STAFF_ROUTES)
@pytest.mark.parametrize("audience", ["customer", "", None])
def test_a_staff_route_refuses_any_other_or_no_audience(path, audience) -> None:
    c = client(Source(person(audience=audience)))
    assert c.get(path).status_code == 403


def test_a_portal_route_takes_the_customer_and_refuses_staff() -> None:
    assert client(Source(person(audience="customer"))).get("/portal").status_code == 200
    assert client(Source(person())).get("/portal").status_code == 403


def test_a_surface_that_says_nothing_accepts_nobody() -> None:
    c = client(Source(person()))
    assert c.get("/stray").status_code == 403
    c.app.state.api_audiences = frozenset()
    c.app.state.facet_audiences = {}
    assert [c.get(path).status_code for path in STAFF_ROUTES] == [403] * 4


def test_the_spec_accepts_one_api_audience_only() -> None:
    with pytest.raises(ValueError, match="at most one"):
        ProductAssemblySpec(name="x", api_audiences=("staff", "customer"))


def test_the_spec_refuses_an_incomplete_source() -> None:
    with pytest.raises(TypeError):
        ProductAssemblySpec(name="x", person_source=object())


def test_permissions_cannot_be_a_bare_string() -> None:
    with pytest.raises(TypeError):
        person(permissions="probe.read")
