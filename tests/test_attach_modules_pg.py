"""Proof with real module screens: an app with its OWN people table and sign-in
attaches settings-admin, durable-timers and template-studio (PostgreSQL).

The host app knows nothing of kernel people: its `PersonSource` reads its own
table, its own form-token check exempts exactly `/modules`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from html.parser import HTMLParser

import dotmac_durable_timers
import dotmac_settings_admin
import dotmac_template_studio
import dotmac_ui
import pytest
from dotmac_kernel import deps, session_runtime
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.capabilities import CapabilityCatalogue
from dotmac_kernel.config import settings
from dotmac_kernel.entitlements import grant_entitlement
from dotmac_kernel.middleware import tenant as tenant_middleware
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.signed_in import SignedInPerson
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
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from tests.process_catalogues import restored_process_catalogues
from tests.test_durable_timers_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    TIMER_VERSIONS,
    _superuser_url,
    _url_for,
)

TENANT_PLANES = ModulePlaneSelection(
    module="durable_timers", planes=(ModulePlane.TENANT, ModulePlane.PLATFORM)
)
# Every permission the three modules' screens ask for.
EVERYTHING = (
    "settings_admin.read",
    "settings_admin.manage",
    "durable_timers.jobs.read",
    "durable_timers.jobs.manage",
    "template_studio.templates.read",
    "template_studio.templates.manage",
)
READ_ONLY_CODES = tuple(c for c in EVERYTHING if c.endswith(".read"))


@pytest.fixture
def _restore_process_catalogues(monkeypatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "csrf_secret", "a-test-form-token-secret-" * 2)
    with restored_process_catalogues():
        yield


@pytest.fixture
def database() -> Iterator[dict[str, str]]:
    """A scratch database: kernel, assembly, template-studio and timers."""
    from alembic import command
    from alembic.config import Config

    superuser = _superuser_url()
    name = f"attach_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in ("app_user", "platform_api", "outbox_dispatcher"):
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    try:
        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        studio = (
            REPO_ROOT / "packages/dotmac-template-studio/src/dotmac_template_studio"
        )
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS} "
            f"{studio / 'migrations/versions'}",
        )
        config.attributes["module_plane_selections"] = (TENANT_PLANES,)
        admin = _url_for(superuser, name, user="app_admin")
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("MIGRATION_DATABASE_URL", admin)
            command.upgrade(config, "heads")
        # The host's OWN people table: nothing of the kernel's.
        with setup.connect() as connection:
            for statement in (
                "CREATE SCHEMA hostapp",
                "CREATE TABLE hostapp.people (session text primary key, id uuid, "
                "tenant_id uuid, name text, codes text, on_leave boolean)",
                "GRANT USAGE ON SCHEMA hostapp TO app_user",
                "GRANT SELECT ON hostapp.people TO app_user",
            ):
                connection.execute(text(statement))
        yield {
            "super": _url_for(superuser, name),
            "app": _url_for(superuser, name, user="app_user"),
        }
    finally:
        setup.dispose()
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


class OwnPeople:
    """The app's `PersonSource` over its own table and its own connection."""

    cookie_names = frozenset({"app_session"})

    def __init__(self, url: str) -> None:
        self.engine = create_engine(url)

    def identify(self, request, *, tenant, surface, audiences):
        session = request.cookies.get("app_session")
        with self.engine.connect() as connection:
            row = connection.execute(
                text("SELECT * FROM hostapp.people WHERE session = :s"),
                {"s": session},
            ).first()
        if row is None:
            return None
        return SignedInPerson(
            id=row.id,
            tenant_id=row.tenant_id,
            display_name=row.name,
            email=None,
            audience="staff",
            permissions=frozenset(filter(None, row.codes.split(","))),
            read_only=row.on_leave,
        )

    def sign_in_url(self, request, *, audiences):
        return "/sign-in"


class _Form(HTMLParser):
    """The first POST form on a page as a browser would submit it."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self.action = ""
        self._in = False
        self._select = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("method") == "post" and not self.action:
            self._in, self.action = True, a.get("action") or ""
        if not self._in:
            return
        if tag == "input" and a.get("name"):
            if a.get("type") not in ("checkbox", "radio") or "checked" in a:
                self.data[a["name"]] = a.get("value") or ""
        if tag == "select":
            self._select = a.get("name") or ""
        if tag == "option" and self._select:
            if "selected" in a or self._select not in self.data:
                self.data[self._select] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self._in = False
        if tag == "select":
            self._select = ""


@pytest.fixture
def world(database, tmp_path, monkeypatch, _restore_process_catalogues):
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    for module in (deps, tenant_middleware, session_runtime):
        monkeypatch.setattr(module, "resolve_database_runtime", lambda: runtime)
    dotmac_settings_admin.configure_audit_writer(write_audit_event)
    dotmac_template_studio.register_contexts(
        dotmac_template_studio.RenderContext(
            name="attach_probe", variables=("recipient_name",), description="probe"
        )
    )
    (tmp_path / "shell.html").write_text(
        '{% extends "base.html" %}{% block content %}host menu'
        "{% block admin_content %}{% endblock %}{% endblock %}"
    )
    people = OwnPeople(database["app"])
    spec = ProductAssemblySpec(
        name="attached_host",
        modules=[
            dotmac_settings_admin.module,
            dotmac_durable_timers.module,
            dotmac_template_studio.module,
        ],
        module_planes=(TENANT_PLANES,),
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

    admin = create_engine(database["super"])
    tenants = {slug: uuid.uuid4() for slug in ("alpha", "beta")}
    sessions = {
        "staff": ("alpha", EVERYTHING, False),
        "reader": ("alpha", READ_ONLY_CODES, False),
        "nobody": ("alpha", (), False),
        "leave": ("alpha", EVERYTHING, True),
        "other": ("beta", EVERYTHING, False),
        "scheduler": ("alpha", (*EVERYTHING, "durable_timers.jobs.schedule"), False),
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
        for session, (slug, codes, on_leave) in sessions.items():
            db.execute(
                text(
                    "INSERT INTO hostapp.people VALUES "
                    "(:s, :id, :t, :s, :codes, :leave)"
                ),
                {
                    "s": session,
                    "id": uuid.uuid4(),
                    "t": tenants[slug],
                    "codes": ",".join(codes),
                    "leave": on_leave,
                },
            )
        db.commit()

    def client(session: str | None) -> TestClient:
        value = TestClient(
            host, base_url="http://alpha.localhost", follow_redirects=False
        )
        if session:
            value.cookies.set("app_session", session)
        return value

    def count(sql: str) -> int:
        with admin.connect() as connection:
            return connection.execute(text(sql)).scalar_one()

    yield client, count
    admin.dispose()
    people.engine.dispose()
    runtime.engine.dispose()


JOBS = "/modules/admin/jobs"
STUDIO = "/modules/admin/templates"


def _pages(client: TestClient) -> dict[str, str]:
    """The three screens' addresses, followed as a person would."""
    index = client.get("/modules/admin/settings")
    assert index.status_code == 303, index.text
    return {
        "settings": "/modules/admin/settings/page/settings.regional",
        "jobs": JOBS,
        "studio": STUDIO,
    }


def _saves(client: TestClient, pages: dict[str, str], token: str, *only) -> dict:
    """One save on each module's screen (or on the named ones)."""
    form = _Form()
    form.feed(client.get(pages["settings"]).text)
    data = {**form.data, "csrf_token": token, "reason": "attach proof"}
    zone = next(k for k, v in data.items() if v == "UTC")
    data[zone] = "Africa/Lagos"
    job = dotmac_durable_timers.module.jobs[0].code
    saves = {
        "settings": lambda: client.post(form.action or pages["settings"], data=data),
        "jobs": lambda: client.post(
            f"{JOBS}/durable_timers/{job}/pause", data={"csrf_token": token}
        ),
        "studio": lambda: client.post(
            STUDIO,
            data={
                "csrf_token": token,
                "slug": "welcome",
                "channel": "email",
                "context": "attach_probe",
                "name": "Welcome",
            },
        ),
    }
    return {name: saves[name]() for name in only or saves}


def _stored(count) -> tuple[int, int, int]:
    return (
        count("SELECT count(*) FROM domain_settings WHERE key = 'timezone'"),
        count("SELECT count(*) FROM audit_events WHERE action LIKE 'durable_timers%'"),
        count("SELECT count(*) FROM mod_tstudio.templates"),
    )


def test_own_person_opens_three_real_module_screens_and_saves(world) -> None:
    client, count = world
    staff = client("staff")
    pages = _pages(staff)
    for name, url in pages.items():
        answer = staff.get(url)
        assert answer.status_code == 200, (name, answer.text[:500])
        assert "host menu" in answer.text, name
        assert 'href="/modules/static/' in answer.text, name
        # Nothing is left pointing outside the prefix, at the host's /static.
        assert '="/static/' not in answer.text, name
        assert 'data-cookie="modules_csrf_token"' in answer.text, name
    token = staff.cookies["modules_csrf_token"]
    assert _stored(count) == (0, 0, 0)

    for name, answer in _saves(staff, pages, "not-the-token").items():
        assert answer.status_code == 403, name
    assert _stored(count) == (0, 0, 0)
    answers = _saves(staff, pages, token, "jobs", "studio")
    assert answers["jobs"].status_code == 303, answers["jobs"].text[-800:]
    assert answers["jobs"].headers["location"] == JOBS
    assert answers["studio"].status_code == 200, answers["studio"].text[-800:]
    assert answers["studio"].headers["HX-Redirect"].startswith(f"{STUDIO}/")
    assert _stored(count) == (0, 1, 1)


def test_own_person_saves_a_setting(world) -> None:
    client, count = world
    staff = client("staff")
    pages = _pages(staff)
    staff.get(pages["settings"])
    token = staff.cookies["modules_csrf_token"]
    answer = _saves(staff, pages, token, "settings")["settings"]
    assert answer.status_code == 303, answer.text[-800:]
    assert "/modules/admin/settings/page/" in answer.headers["location"]
    assert _stored(count) == (1, 0, 0)


@pytest.mark.parametrize("session", ["reader", "leave"])
def test_a_reader_and_a_person_on_leave_read_and_change_nothing(world, session) -> None:
    client, count = world
    person = client(session)
    pages = _pages(person)
    for name, url in pages.items():
        assert person.get(url).status_code == 200, name
    token = person.cookies["modules_csrf_token"]
    form_source = client("staff")
    form = _Form()
    form.feed(form_source.get(pages["settings"]).text)
    job = dotmac_durable_timers.module.jobs[0].code
    attempts = (
        (pages["settings"], {**form.data, "csrf_token": token, "reason": "x"}),
        (f"{JOBS}/durable_timers/{job}/pause", {"csrf_token": token}),
        (STUDIO, {"csrf_token": token, "slug": "no", "channel": "email"}),
    )
    for url, data in attempts:
        answer = person.post(url, data=data)
        assert answer.status_code == 403, (url, answer.text[-300:])
        assert "csrf" not in answer.text.lower(), url
    assert _stored(count) == (0, 0, 0)


def test_refused_wrong_tenant_and_signed_out(world) -> None:
    client, _count = world
    urls = ("/modules/admin/settings", JOBS, STUDIO)
    for url in urls:
        assert client("nobody").get(url).status_code == 403, url
        assert client("other").get(url).status_code == 403, url
        signed_out = client(None).get(url)
        assert signed_out.status_code == 302, url
        assert signed_out.headers["location"].startswith("/sign-in?next=%2Fmodules")


def test_the_run_screens_open_and_their_buttons_are_guarded(world) -> None:
    client, _count = world
    staff = client("staff")
    for view in ("all", "waiting", "failed", "unknown"):
        answer = staff.get(f"{JOBS}/runs?view={view}")
        assert answer.status_code == 200, (view, answer.text[-800:])
        assert "Unknown outcome" in answer.text
    assert staff.get(f"{JOBS}/runs?view=other").status_code == 404
    token = staff.cookies["modules_csrf_token"]
    missing = uuid.uuid4()
    url = f"{JOBS}/runs/{missing}/cancel"
    assert staff.post(url, data={"csrf_token": "wrong"}).status_code == 403
    assert staff.post(url, data={"csrf_token": token}).status_code == 404
    reader = client("reader")
    assert reader.get(f"{JOBS}/runs").status_code == 200
    reader_token = reader.cookies["modules_csrf_token"]
    for command in ("cancel", "checked", "repeat"):
        refused = reader.post(
            f"{JOBS}/runs/{missing}/{command}", data={"csrf_token": reader_token}
        )
        assert refused.status_code == 403, command


def test_a_schedule_is_not_changed_without_the_right(world) -> None:
    """Every other right of the screen is not enough."""
    client, count = world
    job = dotmac_durable_timers.module.jobs[0]
    url = f"/modules/durable-timers/jobs/durable_timers/{job.code}/schedule"
    body = {"interval_seconds": 3600, "seen": "not what is there"}
    stored = "SELECT count(*) FROM mod_timers.job_states"
    # A module's JSON route needs a header a browser cannot send by itself.
    sends = {"authorization": "Bearer attach"}
    for session in ("staff", "reader"):
        person = client(session)
        person.headers.update(sends)
        assert person.put(url, json=body).status_code == 403, session
        reset = person.delete(url, params={"seen": "x"})
        assert reset.status_code == 403, session
    assert count(stored) == 0
    # The route is the real one: with the right, the request is heard.
    allowed = client("scheduler")
    allowed.headers.update(sends)
    answer = allowed.put(url, json=body)
    assert answer.status_code == 409, answer.text  # heard, and `seen` is old


def test_the_schedule_form_refuses_what_was_changed_meanwhile(world) -> None:
    client, count = world
    person = client("scheduler")
    page = person.get(JOBS).text
    assert 'name="seen" value="' in page
    token = person.cookies["modules_csrf_token"]
    job = dotmac_durable_timers.module.jobs[0]
    url = f"{JOBS}/durable_timers/{job.code}/schedule"
    stale = {"csrf_token": token, "interval_seconds": "3600", "seen": "older"}
    refused = person.post(url, data=stale)
    assert refused.status_code == 409, refused.text[-800:]
    assert "reload" in refused.text
    assert count("SELECT count(*) FROM mod_timers.job_states") == 0


def test_a_number_of_thousands_of_digits_gets_a_message(world) -> None:
    client, count = world
    person = client("scheduler")
    person.get(JOBS)
    job = dotmac_durable_timers.module.jobs[0]
    answer = person.post(
        f"{JOBS}/durable_timers/{job.code}/schedule",
        data={
            "csrf_token": person.cookies["modules_csrf_token"],
            "interval_seconds": "9" * 5000,
            "seen": "every 21600s",
        },
    )
    assert answer.status_code == 400, answer.text[-500:]
    assert count("SELECT count(*) FROM mod_timers.job_states") == 0
