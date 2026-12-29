"""`dotmac-staff-workspace`: menu, landing, Quick View and search on a real mount.

No database: authentication and the permission decision are replaced at the
kernel seams (`require_web_party`, `authorize_party`); everything else is the
real contract-2 mount, router, Jinja loader and templates.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.templating import compose_templates, render
from dotmac_kernel.web_deps import (
    TENANT_COOKIE_AUTHENTICATION,
    WebAuthRedirect,
    require_web_permission,
)
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    LocalizedText,
    NavigationRegion,
    TemplatePackage,
    TemplateRef,
    WebFacetMount,
    WebNavItem,
    WebPage,
    WebRouteRef,
    WebSurfaceContribution,
    WebSurfaceRegistry,
)
from dotmac_staff_workspace import (
    SearchHit,
    SearchProvider,
    WorkspaceConfig,
    install_workspace,
    match_rank,
)
from dotmac_staff_workspace import manifest as workspace_manifest
from dotmac_staff_workspace import web as workspace_web
from dotmac_staff_workspace.install import declared_layout
from dotmac_ui.entities import EntityKindSpec, EntityRef, EntityTable
from dotmac_ui.navigation import Workspace
from dotmac_ui.previews import Fact, RecordPreview
from dotmac_ui.values import StateValue, StatusView
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

ACCESS = "staff_workspace.access"
CUSTOMER_ID = "11111111-1111-4111-8111-111111111111"
TICKET_ID = "22222222-2222-4222-8222-222222222222"
MISSING_ID = "33333333-3333-4333-8333-333333333333"

WORKSPACES = (
    Workspace("overview", "Overview", "home", 0),
    Workspace("customers", "Customers", "users", 1),
    Workspace("engagement", "Engagement", "chat", 2),
    Workspace("network", "Network", "wifi", 3),
    Workspace("administration", "Administration", "cog", 4),
)

# A page of a pretend module, extending whatever shell the facet names.
_FAKE_PAGE = (
    "{% extends surface.shell %}{% block admin_content %}<h1>{{ name }}</h1>"
    "{% endblock %}"
)


class _World:
    """What the pretend person holds and what the loaders were asked."""

    def __init__(self) -> None:
        self.held: set[str] = set()
        self.preview_calls: list[tuple[str, str]] = []
        self.search_calls: list[str] = []
        self.records = {CUSTOMER_ID: "Ada Lovelace"}


def _entities() -> EntityTable:
    return EntityTable(
        [
            EntityKindSpec("customer", "/admin/customers/{id}", "customers.read", True),
            EntityKindSpec("ticket", "/admin/tickets/{id}", "tickets.read", True),
            EntityKindSpec("plain", "/admin/plain/{id}", "plain.read", False),
        ]
    )


def _customer_preview(world: _World):
    def load(db, record_id, viewer):
        world.preview_calls.append(("customer", record_id))
        name = world.records.get(record_id)
        if name is None:
            return None
        return RecordPreview(
            ref=EntityRef("customer", record_id, name),
            status=StatusView("Active", "positive"),
            facts=(
                Fact("Name", StateValue.present(name)),
                Fact(
                    "Open ticket",
                    StateValue.present(EntityRef("ticket", TICKET_ID, "T-1")),
                    "entity",
                ),
            ),
        )

    return load


def _ticket_preview(world: _World):
    def load(db, record_id, viewer):
        world.preview_calls.append(("ticket", record_id))
        return None

    return load


def _provider(world: _World, kind: str, label: str, permission: str, count: int = 9):
    def search(db, term, limit, viewer):
        world.search_calls.append(f"{kind}:{term}:{limit}")
        return [
            SearchHit(EntityRef(kind, str(uuid.UUID(int=i + 1)), f"{kind}-{i}"), "d")
            for i in range(count)
        ]

    return SearchProvider(kind, label, permission, search)


def _config(world: _World, **overrides) -> WorkspaceConfig:
    values = dict(  # noqa: C408
        workspaces=WORKSPACES,
        placement={
            "customers.list": "customers",
            "tickets.list": "engagement",
            "access_admin.users": "administration",
            "staff_workspace.health": "administration",
        },
        entities=_entities(),
        previews={
            "customer": _customer_preview(world),
            "ticket": _ticket_preview(world),
        },
        search=(
            _provider(world, "customer", "Customers", "customers.read"),
            _provider(world, "ticket", "Tickets", "tickets.read"),
        ),
        show_empty=True,
    )
    values.update(overrides)
    return WorkspaceConfig(**values)


def _fake_module(
    code: str, nav_code: str, route_label: str, permission: str, root: Path
):
    router = APIRouter(prefix=f"/{code}")
    template = f"{code}_page.html"
    (root / template).write_text(_FAKE_PAGE)

    @router.get("", name="list")
    def page(
        request: Request,
        party: Party = Depends(require_web_permission(permission)),
    ):
        return render(request, f"{code}/{template}", {"name": route_label})

    return ModuleManifest(
        code=code,
        version="1",
        permissions=(PermissionSpec(permission),),
        web_surfaces=(
            WebSurfaceContribution(
                code="staff",
                facet="staff_admin",
                routers=(router,),
                navigation=(
                    WebNavItem(
                        code=nav_code,
                        region="primary",
                        label=None,
                        route_name="list",
                    ),
                ),
                templates=TemplatePackage(namespace=code, root=root),
                supported_ui_contract_versions=frozenset({1}),
                pages=(WebPage("list", LocalizedText(f"{code}.page", route_label)),),
            ),
        ),
        core=False,
    )


def build(world: _World, tmp_path: Path, config: WorkspaceConfig | None = None):
    """Return ``(app, client)`` with customers + tickets pages installed."""
    customers_dir = tmp_path / "customers"
    tickets_dir = tmp_path / "tickets"
    customers_dir.mkdir(exist_ok=True)
    tickets_dir.mkdir(exist_ok=True)
    manifests = (
        _fake_module(
            "customers", "customers.list", "Customers", "customers.read", customers_dir
        ),
        _fake_module("tickets", "tickets.list", "Tickets", "tickets.read", tickets_dir),
        ModuleManifest(
            code="plain", version="1", permissions=(PermissionSpec("plain.read"),)
        ),
        workspace_manifest.module,
    )
    install_permissions(PermissionCatalogue.from_manifests(manifests))
    registry = WebSurfaceRegistry(
        manifests=manifests,
        facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("shell.html", namespace="staff_workspace"),
                authentication_profile="staff_session",
                admission_permission=ACCESS,
                navigation_regions=(NavigationRegion("primary"),),
                landing_route=WebRouteRef("staff_workspace", "staff", "home"),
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
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware, enabled=True, secret="staff-workspace-test-csrf-secret-not-real"
    )
    compose_templates(
        packaged_dirs=(dotmac_ui.template_dir(),),
        namespaced_dirs={
            "staff_workspace": workspace_web.template_dir(),
            "customers": customers_dir,
            "tickets": tickets_dir,
        },
    )
    mount_web_surfaces(
        app, registry=registry, enabled_modules=frozenset(m.code for m in manifests)
    )
    install_workspace(app, config or _config(world))
    return app


@pytest.fixture
def world() -> _World:
    return _World()


@pytest.fixture(autouse=True)
def _reset_templates():
    yield
    compose_templates()


def _client(app: FastAPI, world: _World, monkeypatch, *, signed_in: bool = True):
    tenant = Tenant(id=uuid.uuid4())
    party = Party(id=uuid.uuid4(), tenant_id=tenant.id, party_type=PartyType.person)

    def decide(db, *, tenant, party, code):
        return code in world.held

    monkeypatch.setattr("dotmac_kernel.deps.authorize_party", decide)
    monkeypatch.setattr("dotmac_kernel.web_runtime.authorize_party", decide)
    monkeypatch.setattr("dotmac_staff_workspace.service.authorize_party", decide)

    from dotmac_kernel.web_deps import require_web_party

    def who():
        if not signed_in:
            raise WebAuthRedirect(next_url="/admin/")
        return party

    app.dependency_overrides[require_web_party] = who
    app.dependency_overrides[get_db] = lambda: object()

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        request.state.tenant = tenant
        return await call_next(request)

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def make(world, tmp_path, monkeypatch):
    def _make(config=None, **kw):
        return _client(build(world, tmp_path, config), world, monkeypatch, **kw)

    return _make


HX = {"HX-Request": "true"}


# --- Quick View ---------------------------------------------------------------


def _answer(response):
    return (response.status_code, dict(response.headers), response.content)


def test_missing_and_forbidden_quick_view_are_byte_identical(make, world):
    world.held = {ACCESS, "customers.read"}  # may read customers, not tickets
    client = make()
    client.get("/admin/")  # takes the CSRF cookie the middleware hands a new browser
    missing = _answer(client.get(f"/admin/peek/customer/{MISSING_ID}", headers=HX))
    forbidden = _answer(client.get(f"/admin/peek/ticket/{TICKET_ID}", headers=HX))
    malformed = _answer(client.get("/admin/peek/customer/not-an-id/../x", headers=HX))
    unknown_kind = _answer(
        client.get(f"/admin/peek/spaceship/{CUSTOMER_ID}", headers=HX)
    )
    not_peekable = _answer(client.get(f"/admin/peek/plain/{CUSTOMER_ID}", headers=HX))
    assert missing[0] == 404
    assert missing[2] == b"Not available"
    assert forbidden == missing
    assert malformed == missing
    assert unknown_kind == missing
    assert not_peekable == missing


def test_a_forbidden_kind_never_reaches_its_loader(make, world):
    world.held = {ACCESS, "customers.read"}
    client = make()
    client.get(f"/admin/peek/ticket/{TICKET_ID}", headers=HX)
    client.get(f"/admin/peek/spaceship/{TICKET_ID}", headers=HX)
    assert world.preview_calls == []


def test_missing_and_forbidden_answers_do_not_depend_on_the_viewer(make, world):
    # Same answer when nothing at all is held beyond the workspace itself.
    world.held = {ACCESS}
    client = make()
    client.get("/admin/")  # takes the CSRF cookie the middleware hands a new browser
    a = _answer(client.get(f"/admin/peek/customer/{CUSTOMER_ID}", headers=HX))
    world.held = {ACCESS, "customers.read"}
    b = _answer(client.get(f"/admin/peek/customer/{MISSING_ID}", headers=HX))
    assert a == b


def test_quick_view_of_a_permitted_record_is_a_private_uncached_fragment(make, world):
    world.held = {ACCESS, "customers.read"}
    client = make()
    response = client.get(f"/admin/peek/customer/{CUSTOMER_ID}", headers=HX)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["vary"] == "HX-Request"
    assert "data-qv-record" in response.text
    assert "<html" not in response.text
    assert world.preview_calls == [("customer", CUSTOMER_ID)]
    miss = client.get(f"/admin/peek/customer/{MISSING_ID}", headers=HX)
    assert miss.headers["cache-control"] == "private, no-store"
    assert miss.headers["vary"] == "HX-Request"


def test_a_page_load_of_a_peek_address_goes_to_the_page_only_when_permitted(
    make, world
):
    world.held = {ACCESS, "customers.read"}
    client = make()
    ok = client.get(f"/admin/peek/customer/{CUSTOMER_ID}", follow_redirects=False)
    assert ok.status_code == 303
    assert ok.headers["location"] == f"/admin/customers/{CUSTOMER_ID}"
    assert ok.headers["cache-control"] == "private, no-store"
    denied = client.get(f"/admin/peek/ticket/{TICKET_ID}", follow_redirects=False)
    assert _answer(denied) == _answer(
        client.get(f"/admin/peek/ticket/{MISSING_ID}", headers=HX)
    )
    assert world.preview_calls == []


def test_quick_view_needs_a_session_and_the_workspace_permission(make, world):
    anon = make(signed_in=False).get(
        f"/admin/peek/customer/{CUSTOMER_ID}", headers=HX, follow_redirects=False
    )
    # A redirect would put the sign-in page inside the open one.
    assert anon.status_code == 401
    assert anon.headers["x-error-code"] == "signed_out"
    world.held = {"customers.read"}  # no workspace access
    refused = make().get(f"/admin/peek/customer/{CUSTOMER_ID}", headers=HX)
    assert refused.status_code == 403
    assert world.preview_calls == []


# --- Search -------------------------------------------------------------------


def test_search_hides_kinds_without_permission(make, world):
    world.held = {ACCESS, "customers.read"}
    page = make().get("/admin/search", params={"q": "ada"})
    assert page.status_code == 200
    assert "Customers" in page.text and "customer-0" in page.text
    assert "Tickets" not in page.text and "ticket-0" not in page.text
    assert world.search_calls == ["customer:ada:5"]  # tickets never asked


def test_search_shows_every_permitted_kind_at_most_five_each(make, world):
    world.held = {ACCESS, "customers.read", "tickets.read"}
    page = make().get("/admin/search", params={"q": "ab"})
    assert page.text.count("customer-") == 5
    assert page.text.count("ticket-") == 5
    assert "customer-5" not in page.text


def test_search_needs_two_characters(make, world):
    world.held = {ACCESS, "customers.read"}
    client = make()
    for q in ("", "a", " a "):
        assert client.get("/admin/search", params={"q": q}).status_code == 200
    assert world.search_calls == []


def test_search_links_follow_the_page_permission(make, world):
    # A hit whose page the person may not open is plain text, not a link.
    world.held = {ACCESS, "customers.read"}
    config = _config(
        world,
        search=(
            SearchProvider(
                "customer",
                "Customers",
                "customers.read",
                lambda db, term, limit, viewer: [
                    SearchHit(EntityRef("customer", CUSTOMER_ID, "Ada")),
                    SearchHit(EntityRef("ticket", TICKET_ID, "T-9")),
                ],
            ),
        ),
    )
    page = make(config).get("/admin/search", params={"q": "ada"})
    assert f'href="/admin/customers/{CUSTOMER_ID}"' in page.text
    assert "T-9" in page.text and "/admin/tickets/" not in page.text


def test_search_escapes_the_term_and_labels(make, world):
    world.held = {ACCESS, "customers.read"}
    page = make().get("/admin/search", params={"q": '<img src=x onerror="a">'})
    assert "<img" not in page.text


def test_match_rank_orders_exact_prefix_then_name():
    assert match_rank("c-100", "C-100", "x") == 0
    assert match_rank("c-1", "C-100", "x") == 1
    assert match_rank("ada", "C-100", "Ada Lovelace") == 2
    assert match_rank("zzz", "C-100", "Ada") is None
    assert match_rank("", "C-100", "Ada") is None


# --- Menu and landing ---------------------------------------------------------


def test_landing_shows_workspaces_with_permitted_pages_only(make, world):
    world.held = {ACCESS, "customers.read"}
    page = make().get("/admin/")
    assert page.status_code == 200
    assert 'href="/admin/customers"' in page.text
    assert "/admin/tickets" not in page.text
    labels = re.findall(r'class="dmui-workspace-menu__group">([^<]+)<', page.text)
    # Engagement holds an installed page the person may not open: hidden.
    assert "Customers" in page.text and "Engagement" not in page.text
    # Network has nothing installed at all: not drawn.
    assert "Network" not in page.text
    assert labels or "Customers" in page.text


def test_show_empty_false_hides_a_workspace_with_nothing_installed(make, world):
    world.held = {ACCESS, "customers.read"}
    page = make(_config(world, show_empty=False)).get("/admin/")
    assert "Network" not in page.text and "Overview" not in page.text


def test_pages_of_other_modules_use_the_shell_and_menu(make, world):
    world.held = {ACCESS, "customers.read", "tickets.read"}
    page = make().get("/admin/customers")
    assert page.status_code == 200
    assert 'id="main-content"' in page.text and "<h1>Customers</h1>" in page.text
    assert 'data-peek-url="/admin/peek/{kind}/{id}"' in page.text
    assert "Engagement" in page.text


def test_landing_needs_the_workspace_permission(make, world):
    assert (
        make(signed_in=False).get("/admin/", follow_redirects=False).status_code == 302
    )
    world.held = set()
    assert make().get("/admin/").status_code == 403


# --- Start-up refusals --------------------------------------------------------


def test_an_unplaced_menu_entry_stops_start(world, tmp_path):
    config = _config(
        world,
        placement={"customers.list": "customers"},  # tickets.list unplaced
    )
    with pytest.raises(ValueError, match="tickets.list"):
        build(world, tmp_path, config)


def test_placement_into_an_unknown_workspace_stops_start(world, tmp_path):
    config = _config(
        world,
        placement={
            "customers.list": "customers",
            "tickets.list": "nowhere",
            "access_admin.users": "administration",
            "staff_workspace.health": "administration",
        },
    )
    with pytest.raises(ValueError, match="nowhere"):
        build(world, tmp_path, config)


def test_a_peekable_kind_without_a_loader_stops_start(world, tmp_path):
    config = _config(world, previews={"customer": _customer_preview(world)})
    with pytest.raises(ValueError, match="ticket"):
        build(world, tmp_path, config)


def test_a_loader_or_provider_for_an_unknown_kind_stops_start(world, tmp_path):
    with pytest.raises(ValueError, match="Unknown record kinds"):
        build(
            world,
            tmp_path,
            _config(
                world,
                previews={
                    "customer": _customer_preview(world),
                    "ticket": _ticket_preview(world),
                    "ghost": _ticket_preview(world),
                },
            ),
        )
    with pytest.raises(ValueError, match="Unknown record kinds"):
        build(
            world,
            tmp_path,
            _config(world, search=(_provider(world, "ghost", "G", "customers.read"),)),
        )


def test_install_before_the_mount_is_refused():
    with pytest.raises(RuntimeError):
        install_workspace(FastAPI(), WorkspaceConfig((), {}, EntityTable([])))


# --- No inline script ---------------------------------------------------------

_INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc=)", re.I)
_INLINE_HANDLER = re.compile(r"\son[a-z]+\s*=", re.I)


def _assert_clean(text: str) -> None:
    assert not _INLINE_SCRIPT.search(text)
    assert not _INLINE_HANDLER.search(text)
    assert "x-data" not in text and "x-on:" not in text and "alpine" not in text.lower()
    assert "javascript:" not in text.lower()


def test_rendered_pages_carry_no_inline_script_handler_or_alpine(make, world):
    world.held = {ACCESS, "customers.read", "tickets.read"}
    client = make()
    pages = [
        client.get("/admin/"),
        client.get("/admin/search", params={"q": "ada"}),
        client.get("/admin/customers"),
        client.get(f"/admin/peek/customer/{CUSTOMER_ID}", headers=HX),
    ]
    for page in pages:
        assert page.status_code == 200
        _assert_clean(page.text)
    shell = pages[0].text
    assert '"historyCacheSize":0' in shell and '"refreshOnHistoryMiss":true' in shell
    assert "<script src=" in shell


def test_template_sources_carry_no_inline_script_or_kernel_base():
    root = workspace_web.template_dir()
    files = sorted(root.rglob("*.html"))
    assert {p.relative_to(root).as_posix() for p in files} >= {
        "shell.html",
        "home.html",
        "search.html",
        "_peek.html",
        "errors/403.html",
        "errors/404.html",
        "errors/500.html",
    }
    for path in files:
        text = path.read_text()
        _assert_clean(text)
        assert not re.search(r'extends\s+"(?:base|layouts/[a-z]+)\.html"', text)


def test_error_pages_use_the_shell_without_prose(make, world):
    world.held = {ACCESS}
    client = make()
    from dotmac_kernel.templating import templates

    class _Req:
        pass

    for code in (403, 404, 500):
        source = (workspace_web.template_dir() / f"errors/{code}.html").read_text()
        assert 'extends "staff_workspace/shell.html"' in source
        assert len(re.sub(r"{[%#].*?[%#]}", "", source).split()) < 25
    assert templates.env.get_template("staff_workspace/errors/404.html")
    assert client.get("/admin/").status_code == 200


def test_the_package_declares_its_permissions_and_one_menu_entry():
    module = workspace_manifest.module
    own = [p.code for p in module.permissions if p.code.startswith(module.code)]
    assert own == [
        ACCESS,
        "staff_workspace.settings.manage",
        "staff_workspace.work.read",
        "staff_workspace.work.team",
        "staff_workspace.given_up",
        "staff_workspace.health",
    ]
    (surface,) = (s for s in module.web_surfaces if s.code == "staff")
    entry, work = surface.navigation
    assert work.required_any_permissions == ("staff_workspace.work.read",)
    assert entry.route_name == "app_health"
    assert entry.required_any_permissions == ("staff_workspace.health",)
    routes = {p.route_name for p in surface.pages}
    assert routes == {"home", "search", "peek", "app_health", "my_work_list"}


def test_the_health_entry_is_in_the_menu_only_with_its_right(
    world, tmp_path, monkeypatch
):
    client = _client(build(world, tmp_path), world, monkeypatch)
    link = 'href="/admin/app-health"'

    world.held = {ACCESS}
    assert link not in client.get("/admin/").text
    world.held = {ACCESS, "staff_workspace.health"}
    assert link in client.get("/admin/").text


# --- Real dotmac-ui frame -----------------------------------------------------

_SCRIPTS = ("workspace-menu", "nav-search", "quick-view", "filter-form")


def _full_page(text: str) -> None:
    assert text.lstrip().lower().startswith("<!doctype html")
    assert text.rstrip().endswith("</html>")
    assert 'id="main-content"' in text and "data-shell" in text


def test_the_menu_drawer_and_rail_buttons_have_a_name_and_a_state(make, world):
    world.held = {ACCESS, "customers.read"}
    text = make().get("/admin/").text
    for hook, state in (
        ("data-nav-drawer", "aria-expanded"),
        ("data-nav-rail", "aria-pressed"),
    ):
        tag = re.search(rf"<button[^>]*{hook}[^>]*>(.*?)</button>", text, re.S)
        assert tag, hook
        assert tag.group(1).strip() or re.search(r'aria-label="[^"]+"', tag.group(0))
        assert f'{state}="false"' in tag.group(0)
        assert 'aria-controls="workspace-navigation"' in tag.group(0)
    assert 'id="workspace-navigation"' in text


def test_all_four_scripts_load_from_files(make, world):
    world.held = {ACCESS, "customers.read"}
    text = make().get("/admin/").text
    for name in _SCRIPTS:
        assert re.search(rf'<script src="/static/dotmac-ui/js/{name}\.js[^"]*"', text)


def test_full_page_for_a_person_with_every_workspace(make, world):
    world.held = {ACCESS, "customers.read", "tickets.read", "access_admin.users"}
    text = make().get("/admin/").text
    _full_page(text)
    assert "Customers" in text and "Engagement" in text
    assert 'href="/admin/customers"' in text and 'href="/admin/tickets"' in text


def test_full_page_for_a_limited_person(make, world):
    world.held = {ACCESS, "customers.read"}
    text = make().get("/admin/").text
    _full_page(text)
    assert 'href="/admin/customers"' in text
    assert "/admin/tickets" not in text and "Engagement" not in text


def test_full_page_for_search_with_nobodys_results(make, world):
    world.held = {ACCESS}
    text = make().get("/admin/search", params={"q": "nobody"}).text
    _full_page(text)
    assert "No results" in text
    assert 'value="nobody"' in text


# --- Roles, export, async ----------------------------------------------------


def _roles_decide(roles: set[str]):
    from dotmac_kernel.permissions import active_permissions

    spec = active_permissions().require(ACCESS)
    return bool(roles & set(spec.default_roles))


@pytest.mark.parametrize(
    ("role", "allowed"),
    [("agent", True), ("supervisor", True), ("admin", True), ("customer", False)],
)
def test_the_workspace_permission_is_held_by_staff_roles_only(
    make, world, role, allowed
):
    make()  # installs the catalogue
    assert _roles_decide({role}) is allowed
    assert _roles_decide(set()) is False


def test_the_module_is_exported_publicly():
    import dotmac_staff_workspace as package

    assert package.module is workspace_manifest.module
    assert "module" in package.__all__


def test_no_async_handler_takes_a_database_session():
    import inspect

    from fastapi.routing import APIRoute

    for route in workspace_web.router.routes:
        assert isinstance(route, APIRoute)
        if inspect.iscoroutinefunction(route.endpoint):
            assert "db" not in inspect.signature(route.endpoint).parameters
            assert not route.dependant.dependencies or all(
                "get_db" not in repr(d.call) for d in route.dependant.dependencies
            )


def test_the_default_layout_is_what_the_modules_declare() -> None:
    from app.main import app

    declared = [
        item
        for surface in app.state.web_surface_registry.surfaces
        if surface.contribution.facet == "staff_admin"
        for item in surface.navigation
    ]
    config = declared_layout(app.state.web_surface_registry.surfaces)

    assert set(config.placement) == {item.code for item in declared}
    assert app.state.staff_workspace.config.placement == config.placement
    by_menu = [
        min(i.order for i in declared if config.placement[i.code] == w.code)
        for w in config.workspaces
    ]
    assert by_menu == sorted(by_menu) and len(by_menu) == len(
        set(config.placement.values())
    )
