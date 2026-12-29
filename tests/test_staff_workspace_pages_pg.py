# ruff: noqa: E501, S608
"""List pages in an app with its OWN people and sign-in (PostgreSQL).

The app composes `dotmac_staff_workspace.pages_module` with a made-up module
that declares one list. No identity provider, no kernel person, no sign-in or
user administration of ours is composed.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import replace

import dotmac_ui
import pytest
from dotmac_kernel import deps, session_runtime
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.capabilities import CapabilityCatalogue
from dotmac_kernel.entitlements import grant_entitlement
from dotmac_kernel.host_app import MODULES_ATTR
from dotmac_kernel.middleware import tenant as tenant_middleware
from dotmac_kernel.modules import ModuleRegistry, ModuleRegistryError
from dotmac_kernel.page_addresses import set_kind_page
from dotmac_kernel.records import RecordSpec, record_slot
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebPage,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_staff_workspace import (
    install_app_page,
    install_workspace,
    list_page_handler,
    module,
    pages_module,
    record_page_handler,
)
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from tests.test_attach_modules_pg import (  # noqa: F401
    OwnPeople,
    _restore_process_catalogues,
    database,
)
from tests.test_staff_workspace_lists_pg import PROBE, ROWS, SPEC, headings

CODES = ("staff_workspace.access", "probe.read", "probe.export", "probe.close")


def _record_router() -> APIRouter:
    router = APIRouter(tags=["web"])
    set_kind_page("probe", "/probe")  # a page written by hand says its address
    record_slot(
        router,
        "probe",
        name="probe_record",
        path="/probe/{record_id}",
        permission="probe.read",
    )
    return router


# The list's own columns are the record's facts: the only priority-1 one is the
# title, so the Quick View has no fact of its own.
_SURFACE = PROBE.web_surfaces[0]
RECORDED = replace(
    PROBE,
    web_surfaces=(
        replace(
            _SURFACE,
            routers=(*_SURFACE.routers, _record_router()),
            pages=(
                *_SURFACE.pages,
                WebPage("probe_record", T("probe.one", "Probe record")),
            ),
        ),
    ),
    records=(
        RecordSpec(
            kind="probe",
            name=T("probe.name", "Probe"),
            list_code="probe.list",
            route="probe_record",
            title="name",
            facts="probe.list",
            badges=("state",),
            loader=lambda ctx, key: SPEC.reader.records(ctx, [key]).get(key),
        ),
    ),
)


@pytest.fixture
def world(database, tmp_path, _restore_process_catalogues, monkeypatch):  # noqa: F811
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    for seam in (deps, tenant_middleware, session_runtime):
        monkeypatch.setattr(seam, "resolve_database_runtime", lambda: runtime)
    (tmp_path / "shell.html").write_text(
        '{% extends "base.html" %}{% block content %}host menu'
        "{% block admin_content %}{% endblock %}{% endblock %}"
    )
    people = OwnPeople(database["app"])
    spec = ProductAssemblySpec(
        name="attached_lists",
        modules=[RECORDED, pages_module],
        prerequisite_bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        surface_selection=SELECT_ALL,
        api_documentation=environment_api_documentation_policy(),
        environment="test",
        ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        assembly_template_dir=tmp_path,
        packaged_template_dirs=(dotmac_ui.template_dir(),),
        packaged_static_dirs=(dotmac_ui.static_dir(),),
        stylesheets=(dotmac_ui.stylesheet_url(),),
        platform_surface_enabled=False,
        person_source=people,
        list_page_handler=list_page_handler,
        record_page_handler=record_page_handler,
        api_audiences=("staff",),
        web_facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("shell.html"),  # nosec B604
                authentication_profile="host",
                accepted_audiences=("staff",),
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="host",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="app_session"),
                security_plane=BrowserSecurityPlane.TENANT,
            ),
        ),
    )
    host = FastAPI()
    attach_modules(host, spec)
    install_workspace(getattr(host.state, MODULES_ATTR))

    admin = create_engine(database["super"])
    tenants = {slug: uuid.uuid4() for slug in ("alpha", "beta")}
    sessions = {
        "staff": ("alpha", CODES),
        "reader": ("alpha", ("staff_workspace.access", "probe.read")),
        "outsider": ("alpha", ("probe.read", "probe.export")),
        "nobody": ("alpha", ()),
    }
    with Session(admin) as db:
        for slug, tenant_id in tenants.items():
            db.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, :slug, :slug, true)"
                ),
                {"id": tenant_id, "slug": slug},
            )
        catalogue = CapabilityCatalogue.from_manifests(spec.modules)
        for code in catalogue.codes():
            grant_entitlement(
                db,
                tenant_id=tenants["alpha"],
                capability_code=code,
                catalogue=catalogue,
                source="test",
            )
        for name, (slug, codes) in sessions.items():
            db.execute(
                text(
                    "INSERT INTO hostapp.people VALUES "
                    "(:s, :id, :t, :s, :codes, false)"
                ),
                {
                    "s": name,
                    "id": uuid.uuid4(),
                    "t": tenants[slug],
                    "codes": ",".join(codes),
                },
            )
        for statement in (
            "CREATE TABLE list_probe (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
            "tenant_id uuid NOT NULL, name text NOT NULL, state text NOT NULL DEFAULT 'open', "
            "amount int NOT NULL DEFAULT 0, version int NOT NULL DEFAULT 1, "
            "secret text NOT NULL DEFAULT 'x', created_on date NOT NULL DEFAULT current_date)",
            "ALTER TABLE list_probe ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE list_probe FORCE ROW LEVEL SECURITY",
            "CREATE POLICY probe_tenant ON list_probe USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)",
            "GRANT SELECT, UPDATE ON list_probe TO app_user",
        ):
            db.execute(text(statement))
        for slug, count in (("alpha", ROWS), ("beta", 3)):
            for n in range(count):
                db.execute(
                    text(
                        "INSERT INTO list_probe (tenant_id, name, amount) "
                        "VALUES (:t, :n, :a)"
                    ),
                    {"t": tenants[slug], "n": f"{slug}-{n:02d}", "a": n},
                )
        db.commit()

    def client(session: str | None) -> TestClient:
        value = TestClient(
            host, base_url="http://alpha.localhost", follow_redirects=False
        )
        if session:
            value.cookies.set("app_session", session)
        return value

    def one(sql: str):
        with admin.connect() as connection:
            return connection.execute(text(sql)).scalar_one()

    yield client, one, host
    admin.dispose()
    people.engine.dispose()
    runtime.engine.dispose()


PAGE = "/modules/admin/probe"
TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')


def test_nothing_of_identity_or_sign_in_is_asked_or_served(world) -> None:
    _, _, host = world
    assert pages_module.code == module.code
    assert "identity_admin.v1" not in pages_module.runtime_requires
    assert not pages_module.api_routers
    assert [s.code for s in pages_module.web_surfaces] == ["staff"]
    paths = [
        getattr(route, "path", "") for route in getattr(host.state, MODULES_ATTR).routes
    ]
    assert not [p for p in paths if "login" in p or "/auth" in p or "users" in p]


def test_the_whole_module_and_its_pages_alone_are_never_composed_together() -> None:
    with pytest.raises(ModuleRegistryError):
        ModuleRegistry([module, pages_module])


def test_the_whole_module_still_declares_everything_the_pages_part_does() -> None:
    def codes(manifest):
        return {p.code for p in manifest.permissions}

    assert codes(pages_module) <= codes(module)
    assert set(pages_module.audit_actions) <= set(module.audit_actions)
    assert set(pages_module.words) <= set(module.words)
    assert set(pages_module.runtime_requires) <= set(module.runtime_requires)
    staff = {s.code: s for s in module.web_surfaces}["staff"]
    assert staff == pages_module.web_surfaces[0]


def test_the_apps_own_person_reads_the_list_of_their_tenant_only(world) -> None:
    client, _, _ = world
    page = client("staff").get(PAGE)
    assert page.status_code == 200, page.text
    assert "alpha-00" in page.text and "beta-00" not in page.text
    assert "host menu" in page.text
    assert client("nobody").get(PAGE).status_code == 403
    assert client(None).get(PAGE).status_code in (302, 303, 401)


def test_a_column_choice_is_saved_for_the_apps_own_person(world) -> None:
    client, _, _ = world
    staff, reader = client("staff"), client("reader")
    page = staff.get(PAGE)
    token = TOKEN.search(page.text).group(1)
    saved = staff.post(
        "/modules/admin/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["name", "amount"], "save": "1"},
    )
    assert saved.status_code == 303, saved.text
    assert "Created" not in headings(staff.get(PAGE).text)
    assert "Created" in headings(reader.get(PAGE).text)


def test_an_export_is_the_apps_persons_and_audited_under_their_id(world) -> None:
    client, one, _ = world
    taken = client("staff").get("/modules/admin/lists/probe.list/export")
    assert taken.status_code == 200, taken.text
    assert "alpha-00" in taken.text and "beta-00" not in taken.text
    actor = one("SELECT actor_id FROM audit_events WHERE action = 'list.export'")
    assert actor == str(one("SELECT id FROM hostapp.people WHERE session = 'staff'"))
    refused = client("reader").get("/modules/admin/lists/probe.list/export")
    assert refused.status_code == 404


def test_home_and_search_open_for_the_apps_person(world) -> None:
    client, _, _ = world
    staff = client("staff")
    for address in ("/modules/admin/", "/modules/admin/search?q=a"):
        answer = staff.get(address)
        assert answer.status_code == 200, (address, answer.text[:300])
        assert client("nobody").get(address).status_code == 403


def test_record_links_stay_inside_the_attached_app(world) -> None:
    client, one, _ = world
    staff = client("staff")
    key = one("SELECT id::text FROM list_probe WHERE name = 'alpha-00'")
    peek = staff.get(f"/modules/admin/peek/probe/{key}", headers={"HX-Request": "true"})
    assert peek.status_code == 200, peek.text[:500]
    assert f'href="/modules/admin/probe/{key}"' in peek.text
    assert f'href="/admin/probe/{key}"' not in peek.text
    followed = staff.get(f"/modules/admin/peek/probe/{key}")
    assert followed.headers["location"] == f"/modules/admin/probe/{key}"
    page = staff.get(f"/modules/admin/probe/{key}")
    assert page.status_code == 200, page.text[:500]
    assert "next=%2Fmodules%2Fadmin%2Fprobe" in page.text


def test_no_export_button_for_somebody_the_export_would_turn_away(world) -> None:
    client, _, _ = world
    page = client("outsider").get(PAGE)
    assert page.status_code == 200, page.text[:500]
    assert "/export" not in page.text
    assert "/export" in client("staff").get(PAGE).text
    taken = client("outsider").get("/modules/admin/lists/probe.list/export")
    assert taken.status_code == 403


def test_the_apps_own_frame_is_refused_before_the_workspace_is_set_up(world) -> None:
    _, _, host = world
    state = getattr(host.state, MODULES_ATTR).state
    workspace = state.staff_workspace
    del state.staff_workspace
    with pytest.raises(ValueError, match="install_workspace"):
        install_app_page(host, lambda request: None)
    state.staff_workspace = workspace
