"""Each way the port could be left open, reproduced: `attach_modules` and the
composition refuse it."""

from __future__ import annotations

from dataclasses import replace

import pytest
from dotmac_kernel import deps, web_deps
from dotmac_kernel.app_factory import _PLATFORM_COMPATIBILITY_PROFILE, create_app
from dotmac_kernel.attach import attach_modules, is_attached_path
from dotmac_kernel.config import resolve_production, settings
from dotmac_kernel.deps import get_db, require_user_auth
from dotmac_kernel.middleware.rate_limit import _source_person
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.platform_auth import require_platform_admin
from dotmac_kernel.route_guards import may_answer_under
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import (
    BrowserSecurityPlane,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
)
from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
from starlette.routing import BaseRoute, Mount, Route

from tests.unit.test_attach_modules import (  # noqa: F401 - fixture and helpers
    PERSON,
    TENANT,
    Source,
    _module,
    _no_database,
    host,
    spec,
)


def attached(tmp_path, app=None, **overrides):
    app = app or host()
    modules = attach_modules(app, spec(tmp_path, **overrides))
    modules.dependency_overrides[get_db] = lambda: None
    client = TestClient(app, follow_redirects=False)
    client.cookies.set("app_session", "s")
    return app, client


def with_api(tmp_path, router: APIRouter) -> ModuleManifest:
    return _module(router, tmp_path=tmp_path)


# 1. environment ------------------------------------------------------------


@pytest.mark.parametrize(
    ("stated", "variable", "attach", "production"),
    [
        (None, "", True, True),
        (None, "", False, True),
        (None, "dev", True, True),  # the variable is the host app's own
        (None, "dev", False, False),
        ("dev", "", True, False),
        ("test", "", True, False),
        ("staging", "", True, True),
        ("devv", "", True, True),
        ("", "", False, True),
        ("dev", "production", True, True),
    ],
)
def test_the_environment_is_stated_or_it_is_production(
    monkeypatch, stated, variable, attach, production
) -> None:
    monkeypatch.setattr(settings, "environment", variable)
    assert resolve_production(stated, attached=attach) is production


def test_two_contradicting_statements_are_refused(monkeypatch) -> None:
    monkeypatch.setattr(settings, "environment", "dev")
    with pytest.raises(ValueError, match="state one environment"):
        resolve_production("production", attached=True)


def test_an_unstated_environment_refuses_what_development_only_warns_about(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "environment", "")
    monkeypatch.setattr(settings, "trusted_hosts", "")
    app, _ = attached(tmp_path, environment=None)
    with pytest.raises(RuntimeError, match="in production"):
        with TestClient(app):
            pass


def test_an_unstated_environment_gets_secure_cookies(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "environment", "")
    _, client = attached(tmp_path, environment=None)
    client.base_url = "https://testserver"
    cookie = client.get("/modules/admin/probe").headers["set-cookie"]
    assert "Secure" in cookie


@pytest.mark.parametrize(
    ("name", "value"),
    [("csrf_enabled", False), ("csrf_secret", "dev-insecure-change-me")],
)
def test_attaching_needs_the_form_token_in_every_environment(
    tmp_path, monkeypatch, name, value
) -> None:
    monkeypatch.setattr(settings, name, value)
    with pytest.raises(ValueError, match="CSRF"):
        attach_modules(host(), spec(tmp_path, environment="dev"))


# 2. no source --------------------------------------------------------------


def test_attaching_without_a_source_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="person_source"):
        attach_modules(host(), spec(tmp_path, person_source=None))


# 3. the operators' sign-in ---------------------------------------------------


def operator_api(tmp_path) -> ModuleManifest:
    router = APIRouter(prefix="/api/probe")
    router.add_api_route(
        "/operator",
        lambda: {},
        dependencies=[Depends(require_platform_admin)],
    )
    return with_api(tmp_path, router)


def test_an_operator_guard_on_an_attached_route_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="operator guard"):
        attach_modules(host(), spec(tmp_path, module=operator_api(tmp_path)))


def test_the_operators_console_is_composed_only_on_purpose(tmp_path) -> None:
    attach_modules(
        host(),
        spec(tmp_path, module=operator_api(tmp_path)),
        operator_console=True,
    )


def test_an_operator_facet_is_refused(tmp_path) -> None:
    base = spec(tmp_path)
    operator = WebFacetMount(
        code="operators",
        url_prefix="/platform",
        shell=TemplateRef("shell.html"),  # nosec B604
        authentication_profile=_PLATFORM_COMPATIBILITY_PROFILE.code,
        navigation_regions=(NavigationRegion("primary"),),
    )
    assert _PLATFORM_COMPATIBILITY_PROFILE.security_plane is (
        BrowserSecurityPlane.PLATFORM
    )
    with pytest.raises(ValueError, match="operator sign-in"):
        attach_modules(
            host(),
            replace(
                base,
                web_facets=(*base.web_facets, operator),
                authentication_profiles=(
                    *base.authentication_profiles,
                    _PLATFORM_COMPATIBILITY_PROFILE,
                ),
            ),
        )


def test_a_facet_login_route_is_refused(tmp_path) -> None:
    base = spec(tmp_path)
    reference = WebRouteRef("probe", "staff", "index")
    facet = replace(
        base.web_facets[0], login_route=reference, entry_routes=(reference,)
    )
    with pytest.raises(ValueError, match="login or entry route"):
        attach_modules(host(), replace(base, web_facets=(facet,)))


def test_production_serves_no_operator_document_under_the_prefix(
    tmp_path, monkeypatch
) -> None:
    from dotmac_kernel.api_documentation import environment_api_documentation_policy

    _, client = attached(
        tmp_path,
        api_documentation=environment_api_documentation_policy("production"),
    )
    assert client.get("/modules/openapi.json").status_code == 404


# 4. a route no guard stands behind -------------------------------------------


def open_get(tmp_path, *methods: str) -> ModuleManifest:
    router = APIRouter(prefix="/api/probe")
    router.add_api_route("/open", lambda: {"open": True}, methods=list(methods))
    return with_api(tmp_path, router)


def test_an_unguarded_read_stops_the_start(tmp_path) -> None:
    with pytest.raises(ValueError, match="no sign-in guard on GET /api/probe/open"):
        attach_modules(host(), spec(tmp_path, module=open_get(tmp_path, "GET")))


def test_a_route_declared_public_starts(tmp_path) -> None:
    _, client = attached(
        tmp_path,
        module=open_get(tmp_path, "GET"),
        unguarded_routes=("GET /api/probe/open",),
    )
    assert client.get("/modules/api/probe/open").json() == {"open": True}


def test_a_public_declaration_that_names_nothing_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="names no unguarded route"):
        attach_modules(
            host(), spec(tmp_path, unguarded_routes=("GET /api/probe/gone",))
        )


def test_nothing_that_changes_is_public_on_an_attached_part(tmp_path) -> None:
    router = APIRouter(prefix="/api/probe")
    router.add_api_route(
        "/open",
        lambda: {},
        methods=["POST"],
        dependencies=[Depends(require_user_auth)],
    )
    router.add_api_route("/shut", lambda: {}, methods=["POST"])
    with pytest.raises(ValueError, match="POST /api/probe/shut"):
        attach_modules(
            host(),
            spec(
                tmp_path,
                module=with_api(tmp_path, router),
                unguarded_routes=("POST /api/probe/shut",),
            ),
        )


def test_a_websocket_is_refused(tmp_path) -> None:
    router = APIRouter(prefix="/api/probe")

    @router.websocket("/live")
    async def live(socket: WebSocket) -> None:
        await socket.accept()

    with pytest.raises(ValueError, match="APIWebSocketRoute"):
        attach_modules(host(), spec(tmp_path, module=with_api(tmp_path, router)))


def test_a_whole_app_with_a_source_is_held_to_the_same_rule(tmp_path) -> None:
    with pytest.raises(ValueError, match="no sign-in guard on GET /api/probe/open"):
        create_app(spec(tmp_path, module=open_get(tmp_path, "GET")))


# 5. the app's routes under the exempted prefix -------------------------------


def one(path: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_api_route(path, lambda: None, methods=["POST"])
    return app


@pytest.mark.parametrize(
    "path",
    [
        "/modules",
        "/modules/{x}",
        "/{a}/{b}",
        "/{a}/{b}/{c}/{d}",
        "/{a}/",
        "/{rest:path}",
        "/m{rest:path}",
        "/{section}/x",
    ],
)
def test_a_route_that_could_answer_under_the_prefix_is_found(tmp_path, path) -> None:
    with pytest.raises(ValueError, match="already serves routes"):
        attach_modules(one(path), spec(tmp_path))


def test_a_route_inside_an_included_router_is_found(tmp_path) -> None:
    app = FastAPI()
    router = APIRouter(prefix="/modules/admin")
    router.add_api_route("/probe", lambda: None, methods=["POST"])
    app.include_router(router)
    with pytest.raises(ValueError, match="already serves routes"):
        attach_modules(app, spec(tmp_path))


@pytest.mark.parametrize(
    "path", ["/modules-old/{x}", "/{id:int}/x", "/home/{rest:path}"]
)
def test_a_route_that_cannot_answer_there_is_accepted(tmp_path, path) -> None:
    attach_modules(one(path), spec(tmp_path))


def test_a_variable_segment_that_answers_the_prefix_is_refused_by_name(
    tmp_path,
) -> None:
    host = FastAPI()

    @host.get("/{page}", name="catch_page")
    def catch_page(page: str) -> str:
        return page

    with pytest.raises(ValueError, match=r"can answer it: /\{page\} \(catch_page\)"):
        attach_modules(host, spec(tmp_path))


def test_what_cannot_be_decided_is_refused() -> None:
    class Custom(BaseRoute):
        path = "/elsewhere"

    assert may_answer_under(Custom(), "/modules")
    assert may_answer_under(Mount("", app=FastAPI()), "/modules")
    assert not may_answer_under(Mount("/files", app=FastAPI()), "/modules")
    assert may_answer_under(Route("/{a}/{b}", lambda r: None), "/modules")


# should fix ------------------------------------------------------------------


def test_the_source_is_asked_before_the_module_session_opens(
    tmp_path, monkeypatch
) -> None:
    order: list[str] = []

    class Recording(Source):
        def identify(self, request, *, tenant, surface, audiences):
            order.append(f"asked:{sorted(audiences)}")
            return PERSON

    def session(*arguments):
        order.append("session")
        yield None

    monkeypatch.setattr(deps, "serve_request_session", session)
    router = APIRouter(prefix="/api/probe")

    @router.get("/rows")
    def rows(db=Depends(get_db), p=Depends(require_user_auth)) -> dict:
        return {}

    app = host()
    attach_modules(
        app,
        spec(
            tmp_path,
            module=with_api(tmp_path, router),
            person_source=Recording(),
            api_audiences=("staff",),
        ),
    )
    client = TestClient(app, headers={"Authorization": "Bearer t"})
    assert client.get("/modules/api/probe/rows").status_code == 200
    assert order == ["asked:['staff']", "session"]


def test_the_sign_in_address_is_told_the_audience(tmp_path) -> None:
    wanted: list[frozenset[str]] = []

    class Nobody(Source):
        def identify(self, request, *, tenant, surface, audiences):
            return None

        def sign_in_url(self, request, *, audiences):
            wanted.append(audiences)
            return "/login"

    _, client = attached(tmp_path, person_source=Nobody())
    assert client.get("/modules/admin/probe").status_code == 302
    assert wanted == [frozenset({"staff"})]


def test_a_cookie_the_source_does_not_read_is_refused(tmp_path) -> None:
    class Other(Source):
        cookie_names = frozenset({"erp_session"})

    with pytest.raises(ValueError, match="does not declare"):
        attach_modules(host(), spec(tmp_path, person_source=Other()))


def test_a_form_token_is_bound_to_every_cookie_the_source_reads(tmp_path) -> None:
    class Two(Source):
        cookie_names = frozenset({"app_session", "app_refresh"})

    _, client = attached(tmp_path, person_source=Two())
    token = client.get("/modules/admin/probe").text.split("|")[1]
    send = {"X-CSRF-Token": token, "Origin": "http://testserver"}
    assert client.post("/modules/admin/probe", headers=send).status_code == 200
    client.cookies.set("app_refresh", "another sign-in")
    assert client.post("/modules/admin/probe", headers=send).status_code == 403


def test_a_source_must_declare_its_cookies(tmp_path) -> None:
    class Silent(Source):
        cookie_names = frozenset()

    with pytest.raises(TypeError, match="cookie_names"):
        spec(tmp_path, person_source=Silent())


@pytest.mark.parametrize(
    "loose",
    [
        {"all_permissions": "false"},
        {"read_only": None},
        {"permissions": {"probe.read": False}},
        {"permissions": [1]},
    ],
)
def test_a_loosely_typed_person_is_refused(loose) -> None:
    with pytest.raises(TypeError):
        replace(PERSON, **loose)


@pytest.mark.parametrize(("read_only", "status"), [(False, 403), (True, 200)])
def test_acting_for_another_is_read_only(tmp_path, read_only, status) -> None:
    class Viewing(Source):
        def identify(self, request, *, tenant, surface, audiences):
            return replace(PERSON, on_behalf_of=PERSON.id, read_only=read_only)

    _, client = attached(tmp_path, person_source=Viewing())
    assert client.get("/modules/admin/probe").status_code == status


@pytest.mark.parametrize(
    "guard", [require_web_party, require_user_auth, require_platform_admin]
)
def test_a_kernel_guard_on_the_apps_own_route_is_refused(tmp_path, guard) -> None:
    app = host()
    app.add_api_route("/mine", lambda: None, dependencies=[Depends(guard)])
    with pytest.raises(ValueError, match="second login"):
        attach_modules(app, spec(tmp_path))


def test_a_kernel_guard_added_after_attaching_stops_the_start(tmp_path) -> None:
    app, _ = attached(tmp_path)
    app.add_api_route(
        "/mine",
        lambda: None,
        dependencies=[Depends(web_deps.require_web_permission("probe.read"))],
    )
    with pytest.raises(RuntimeError, match="second login"):
        with TestClient(app):
            pass


def test_attaching_twice_is_refused(tmp_path) -> None:
    app, _ = attached(tmp_path)
    with pytest.raises(ValueError, match="once"):
        attach_modules(app, spec(tmp_path), prefix="/more")


def test_the_apps_own_request_state_is_left_alone(tmp_path) -> None:
    seen: list[tuple] = []
    app = FastAPI()

    @app.middleware("http")
    async def own(request: Request, call_next):
        request.state.csrf_token = "the apps own"
        answer = await call_next(request)
        seen.append(
            (
                request.state.csrf_token,
                getattr(request.state, "tenant", "unset"),
                request.app is app,
            )
        )
        return answer

    _, client = attached(tmp_path, app=app)
    assert client.get("/modules/admin/probe").status_code == 200
    assert seen == [("the apps own", "unset", True)]


@pytest.mark.parametrize(
    ("path", "inside"),
    [("/modules/x", True), ("/modules-old/x", False), ("/modules", False)],
)
def test_the_exemption_helper_takes_the_prefix_only(path, inside) -> None:
    assert is_attached_path(path) is inside


def test_the_source_names_the_person_for_the_request_budget() -> None:
    class Signed(Source):
        def rate_limit_subject(self, request):
            return request.headers.get("x-verified")

    def request(value: str) -> Request:
        headers = [(b"x-verified", value.encode())] if value else []
        return Request(
            {"type": "http", "headers": headers, "state": {"tenant": TENANT}}
        )

    assert _source_person(request("ada"), Signed()) != _source_person(
        request("ben"), Signed()
    )
    assert _source_person(request(""), Signed()) is None
    assert _source_person(request("ada"), Source()) is None


def test_two_people_of_one_office_have_their_own_budget(tmp_path, monkeypatch) -> None:
    class Signed(Source):
        def rate_limit_subject(self, request):
            return request.headers.get("x-verified")

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_requests", 100)
    monkeypatch.setattr(settings, "rate_limit_person_requests", 1)
    _, client = attached(tmp_path, person_source=Signed())

    def get(who: str) -> int:
        return client.get(
            "/modules/admin/probe", headers={"x-verified": who}
        ).status_code

    assert [get("ada"), get("ada"), get("ben")] == [200, 429, 200]
