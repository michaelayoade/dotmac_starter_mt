"""The connection page on real PostgreSQL, as ``app_user``, two organisations.

Real: the routes, templates, CSRF and permission guards, row security, the
sealed password, the queued test run and the feed connector's read. Made up: the
other application, a small HTTP server on this machine that the connector's
``connect`` seam dials in place of a documentation address.
"""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import ClassVar

import dotmac_ui
import pytest
from dotmac_app_sync import (
    FEED_FORMAT,
    FORMAT_HEADER,
    KEY_HEADER,
    RESOURCE_HEADER,
    SOURCE_HEADER,
)
from dotmac_connector_app_feed import AppFeedPlugin
from dotmac_durable_timers.manifest import module as timers
from dotmac_durable_timers.tasks import list_runs
from dotmac_integration import connection_test, connections, screens
from dotmac_integration.connector_source import install_connector_source
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.web import template_dir
from dotmac_kernel import (
    audit_actions,
    config,
    setting_domains,
    setting_scopes,
    source_applications,
)
from dotmac_kernel import contributions as contribution_state
from dotmac_kernel import outbox_event_types as outbox_state
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRF_COOKIE, CSRFMiddleware, require_csrf
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from scripts import connector_forms
from tests.record_app_key import record_app_key
from tests.test_durable_timers_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    TIMER_VERSIONS,
    _superuser_url,
    _url_for,
)
from tests.test_integration_isolation import INTEGRATION_VERSIONS
from tests.test_integration_organisation_pg import _activate, _key

EVERY = connector_forms.plugins(REPO_ROOT)[0]
PASSWORD = "made-up-read-key-7f3a9c2e5b81"
WRONG = "another-made-up-key-0d4e6f1a"
FLOW = FlowSpec(
    code="staff_status",
    label=LocalizedText("probe.flow.staff", "Staff status"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="staff_status",
    source_application="other_app",
    apply=lambda db, record: None,
    record_kinds=(),
)
FLOWS = ModuleManifest(
    code="probe_flows",
    version="1.0.0",
    dependencies=("integration",),
    contributions=(Contribution(FLOW_POINT, FLOW),),
)


def _viewer_may_read(module: ModuleManifest) -> ModuleManifest:
    return replace(
        module,
        permissions=tuple(
            replace(p, default_roles=("admin", "viewer"))
            if p.code == "integration.connections.read"
            else p
            for p in module.permissions
        ),
    )


MODULES = [timers, _viewer_may_read(screens.module), FLOWS]


class _OtherApp(BaseHTTPRequestHandler):
    #: How far behind the other application's list is.
    behind = timedelta()
    #: The paths asked for, a status to answer with, and what happens meanwhile.
    asked: ClassVar[list[str]] = []
    status = 200
    during: Callable[[], None] | None = None

    def do_GET(self) -> None:
        type(self).asked.append(self.path)
        if type(self).during is not None:
            type(self).during()
        if self.headers.get(KEY_HEADER) != PASSWORD:
            self.send_response(401)
            self.end_headers()
            return
        if self.status != 200:
            self.send_response(self.status)
            self.end_headers()
            return
        body = json.dumps(
            {
                "items": [],
                "next_cursor": None,
                "has_more": False,
                "horizon": (datetime.now(UTC) - self.behind).isoformat(),
                "fence": "complete",
            }
        ).encode()
        self.send_response(200)
        self.send_header(FORMAT_HEADER, FEED_FORMAT)
        self.send_header(SOURCE_HEADER, "other_app")
        self.send_header(RESOURCE_HEADER, self.path.split("/")[3])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def urls() -> Iterator[tuple[str, str]]:
    from alembic.config import Config

    from alembic import command

    superuser = _superuser_url()
    name = f"intg_page_{uuid.uuid4().hex[:12]}"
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
    setup.dispose()
    try:
        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS} "
            f"{INTEGRATION_VERSIONS}",
        )
        config.attributes["module_plane_selections"] = (
            ModulePlaneSelection(module="durable_timers", planes=(ModulePlane.TENANT,)),
        )
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(config, "heads")
        recorder = create_engine(_url_for(superuser, name))
        record_app_key(recorder)
        recorder.dispose()
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


@pytest.fixture
def composed(
    kept_catalogues: None, monkeypatch: pytest.MonkeyPatch, urls, tmp_path
) -> Iterator[None]:
    monkeypatch.setattr(settings, "environment", "development")  # plain HTTP
    monkeypatch.setattr(contribution_state, "_active", None)
    install_contributions(ContributionRegistry(MODULES))
    for state, registry in (
        (outbox_state, outbox_state.OutboxEventTypeRegistry),
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(state, "_active_registry", registry.from_manifests(MODULES))
    monkeypatch.setattr(
        setting_scopes,
        "_active",
        setting_scopes.ScopeKindRegistry.from_manifests(MODULES),
    )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    key = _key("ak-test")
    sc.install_app_keys([key])
    _activate(urls[0], key.key_id)
    install_permissions(PermissionCatalogue.from_manifests(MODULES))
    layouts = tmp_path / "assembly" / "layouts"
    layouts.mkdir(parents=True)
    (layouts / "admin.html").write_text(
        "{% block admin_content %}{% endblock %}", encoding="utf-8"
    )
    compose_templates(
        assembly_dir=tmp_path / "assembly",
        packaged_dirs=(dotmac_ui.template_dir(),),
        namespaced_dirs={"integration": template_dir()},
    )
    yield
    compose_templates()
    install_permissions(PermissionCatalogue([]))
    install_connector_source(None)
    sc.clear_app_keys()


@pytest.fixture
def other_app(composed) -> Iterator[None]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OtherApp)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def connect(address, timeout):
        assert address == ("127.0.0.1", 443)
        return socket.create_connection(server.server_address, timeout)

    registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))
    install_connector_source(lambda: registry)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()


class Env:
    def __init__(self, urls, app, people) -> None:
        self.urls, self.app, self.people = urls, app, people
        self.admin = create_engine(urls[0])
        self.online = create_engine(urls[1])

    def client(self, who: str) -> TestClient:
        tenant, party = self.people[who]
        client = TestClient(
            self.app,
            headers={"x-test-tenant": str(tenant), "x-test-party": str(party)},
            follow_redirects=False,
        )
        client.cookies.set("session", "made-up")
        return client

    def page(self, who: str, path: str) -> dict[str, str]:
        """The hidden versions of the forms on a connection's page."""
        response = self.client(who).get(path)
        return {
            name: value
            for name, value in re.findall(
                r'name="((?:\w+__)?version)" value="(\w+)"', response.text
            )
        }

    def post(
        self,
        who: str,
        path: str,
        data: dict[str, str] | None = None,
        *,
        seen: dict[str, str] | None = None,
    ):
        """Post as from a page just opened, or one opened as ``seen`` says."""
        if seen is None:
            found = re.match(r"(/connections/[0-9a-f-]{36})(/flows/\w+)?$", path)
            seen = self.page(who, found.group(1)) if found else {}
        data = {**seen, **(data or {})}
        client = self.client(who)
        client.get("/connections")
        token = client.cookies.get(CSRF_COOKIE, "")
        return client.post(path, data={**data, "csrf_token": token})

    def rows(self, sql: str, **params):
        with self.admin.connect() as connection:
            return connection.execute(text(sql), params).all()

    def audit(self, tenant: uuid.UUID, action: str):
        return self.rows(
            "SELECT actor_id, details FROM audit_events WHERE tenant_id = :t "
            "AND action = :a ORDER BY created_at",
            t=tenant,
            a=action,
        )

    @contextmanager
    def session(self, tenant: uuid.UUID) -> Iterator[Session]:
        with Session(self.online) as db:
            db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant)},
            )
            assert db.scalar(text("SELECT current_user")) == "app_user"
            yield db
            db.commit()


@pytest.fixture
def env(urls, other_app) -> Iterator[Env]:
    people: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
    admin_engine = create_engine(urls[0])
    with Session(admin_engine) as db:
        for label in ("a", "b"):
            tenant = Tenant(slug=f"p-{uuid.uuid4().hex[:12]}", name=label)
            db.add(tenant)
            db.flush()
            for who in ("admin", "viewer", "nobody"):
                party = Party(
                    tenant_id=tenant.id,
                    party_type=PartyType.person,
                    display_name=who,
                )
                db.add(party)
                db.flush()
                if who != "nobody":
                    role = Role(tenant_id=tenant.id, slug=who, name=who)
                    db.add(role)
                    db.flush()
                    db.add(
                        PartyRoleGrant(
                            tenant_id=tenant.id, party_id=party.id, role_id=role.id
                        )
                    )
                key = who if label == "a" else f"{who}_b"
                people[key] = (tenant.id, party.id)
        db.commit()
    app_engine = create_engine(urls[1])

    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware,
        secret="test-secret-" + "x" * 32,
        session_cookie_names=("session",),
    )

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        with Session(admin_engine) as db:
            tenant = db.get(Tenant, uuid.UUID(request.headers["x-test-tenant"]))
            db.expunge(tenant)
        request.state.tenant = tenant
        return await call_next(request)

    def _db(request: Request) -> Iterator[Session]:
        session = Session(app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(request.state.tenant.id)},
        )
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _party(request: Request) -> Party:
        with Session(admin_engine) as db:
            party = db.get(Party, uuid.UUID(request.headers["x-test-party"]))
            if party is None:
                raise HTTPException(status_code=401)
            db.expunge(party)
        return party

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_web_party] = _party
    for surface in screens.module.web_surfaces:
        for router in surface.routers:
            app.include_router(router, dependencies=[Depends(require_csrf)])
    found = Env(urls, app, people)
    try:
        yield found
    finally:
        found.admin.dispose()
        found.online.dispose()
        app_engine.dispose()
        admin_engine.dispose()


def _form(**changes: str) -> dict[str, str]:
    values = {
        "kind": "app_feed",
        "name": "Other app",
        "c_address": "127.0.0.1",
        "c_port": "443",
        "c_source_application": "other_app",
        "allowed_range": "127.0.0.0/8",
        "p_app_feed_key": PASSWORD,
    }
    values.update(changes)
    return values


def _new_form(**changes: str) -> dict[str, str]:
    """Adding one outside production says what it reaches."""
    return _form(reaches="real", **changes)


def _add(env: Env, who: str = "admin", **changes: str) -> uuid.UUID:
    response = env.post(who, "/connections/new", _new_form(**changes))
    assert response.status_code == 303, response.text
    return uuid.UUID(response.headers["location"].rsplit("/", 1)[1])


def _work(env: Env, who: str = "admin") -> None:
    """Run the one queued test as the worker would."""
    tenant = env.people[who][0]
    with env.session(tenant) as db:
        (run,) = (r for r in list_runs(db, tenant_id=tenant) if r.status == "queued")
    args = env.rows("SELECT args FROM mod_timers.task_runs WHERE id = :i", i=run.id)[0][
        0
    ]
    sessions = SimpleNamespace(transaction=lambda: env.session(tenant))
    connection_test.run(
        sessions,
        connection_test.ConnectionTestArgs(**args),
        SimpleNamespace(tenant_id=tenant, run_id=run.id),
    )
    with env.admin.begin() as connection:
        connection.execute(
            text("UPDATE mod_timers.task_runs SET status = 'succeeded' WHERE id = :i"),
            {"i": run.id},
        )


def _state(env: Env, connection_id: uuid.UUID) -> tuple:
    return env.rows(
        "SELECT i.state, r.validation_status, r.validation_errors "
        "FROM mod_intg.tenant_connector_installations i "
        "JOIN mod_intg.tenant_connector_config_revisions r "
        "ON r.id = i.current_config_revision_id WHERE i.id = :i",
        i=connection_id,
    )[0]


def test_a_password_is_sealed_and_never_shown_recorded_or_returned(env: Env) -> None:
    connection_id = _add(env)
    detail = env.client("admin").get(f"/connections/{connection_id}")
    listing = env.client("admin").get("/connections")
    assert detail.status_code == listing.status_code == 200
    for page in (detail.text, listing.text):
        assert PASSWORD not in page
    assert 'name="p_app_feed_key" type="password" value=""' in detail.text
    ((sealed,),) = env.rows(
        "SELECT sealed_value FROM mod_intg.tenant_connector_secrets "
        "WHERE installation_id = :i",
        i=connection_id,
    )
    assert PASSWORD not in sealed
    tenant, party = env.people["admin"]
    ((actor, details),) = env.audit(tenant, "integration.connection.created")
    assert actor == str(party) and details["password_entered"] is True
    everything = env.rows("SELECT details::text FROM audit_events")
    assert all(PASSWORD not in row[0] for row in everything)


def test_a_value_outside_its_limits_is_refused_and_nothing_stored(env: Env) -> None:
    response = env.post("admin", "/connections/new", _new_form(c_port="70000"))
    assert response.status_code == 200
    assert "A number from 1 to 65535" in response.text
    assert PASSWORD not in response.text
    assert env.rows(
        "SELECT count(*) FROM mod_intg.tenant_connector_installations "
        "WHERE tenant_id = :t",
        t=env.people["admin"][0],
    ) == [(0,)]

    connection_id = _add(env)
    flow = f"/connections/{connection_id}/flows/staff_status"
    good = {
        "staff_status__interval_seconds": "60",
        "staff_status__batch_limit": "100",
        "staff_status__max_retry_wait_seconds": "900",
        "staff_status__max_lag_minutes": "15",
    }
    for name, bad in (
        ("batch_limit", "501"),
        ("interval_seconds", "59"),
        ("max_retry_wait_seconds", "59"),
        ("max_lag_minutes", "0"),
        ("max_lag_minutes", "soon"),
    ):
        response = env.post("admin", flow, {**good, f"staff_status__{name}": bad})
        assert response.status_code == 200, name
        assert "A whole number from" in response.text, name
    tenant, party = env.people["admin"]
    assert env.audit(tenant, "integration.flow.changed") == []

    response = env.post(
        "admin",
        flow,
        {**good, "staff_status__enabled": "on", "staff_status__batch_limit": "250"},
    )
    assert response.status_code == 303, response.text
    ((actor, details),) = env.audit(tenant, "integration.flow.changed")
    assert actor == str(party)
    assert details["changed"] == {
        "enabled": [False, True],
        "batch_limit": [100, 250],
    }
    page = env.client("admin").get(f"/connections/{connection_id}").text
    assert 'value="250"' in page
    assert (
        env.post("admin", f"/connections/{connection_id}/flows/leave", good).status_code
        == 404
    )


def test_another_organisation_sees_and_changes_nothing(env: Env) -> None:
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    stranger = env.client("admin_b")
    assert stranger.get(path).status_code == 404
    assert str(connection_id) not in stranger.get("/connections").text
    before = _state(env, connection_id)
    for target, data in (
        (path, _form(c_address="192.0.2.99")),
        (f"{path}/test", {"activate": "on"}),
        (f"{path}/pause", {}),
        (f"{path}/flows/staff_status", {"staff_status__enabled": "on"}),
    ):
        assert env.post("admin_b", target, data).status_code == 404, target
    assert _state(env, connection_id) == before
    tenant_b = env.people["admin_b"][0]
    with env.session(tenant_b) as db:
        for statement in (
            "SELECT count(*) FROM mod_intg.tenant_connector_installations",
            "SELECT count(*) FROM mod_intg.tenant_connector_config_revisions",
            "SELECT count(*) FROM mod_intg.tenant_connector_secrets",
        ):
            assert db.scalar(text(statement)) == 0
        assert not list_runs(db, tenant_id=tenant_b)


def test_viewing_and_changing_are_separate_rights(env: Env) -> None:
    # Both organisations' admin and viewer exist; this is organisation a.
    connection_id = _add(env)
    path = f"/connections/{connection_id}"
    seen = env.client("viewer").get(path)
    assert seen.status_code == 200
    assert "p_app_feed_key" not in seen.text and "Pause" not in seen.text
    assert "Test connection" not in seen.text and "<fieldset disabled>" in seen.text
    assert env.client("viewer").get("/connections/new?kind=app_feed").status_code == 403
    for target in (path, f"{path}/test", f"{path}/pause", f"{path}/flows/staff_status"):
        assert env.post("viewer", target, _form()).status_code == 403, target
    for target in ("/connections", path):
        assert env.client("nobody").get(target).status_code == 403, target


def test_the_test_really_reads_and_only_a_pass_turns_it_on(env: Env) -> None:
    connection_id = _add(env, p_app_feed_key=WRONG)
    path = f"/connections/{connection_id}"
    assert env.post("admin", f"{path}/test", {"activate": "on"}).status_code == 303
    assert _state(env, connection_id)[:2] == ("draft", "pending")
    _work(env)
    assert _state(env, connection_id) == ("draft", "invalid", ["login_refused"])
    page = env.client("admin").get(path).text
    assert "Test failed: login refused" in page and WRONG not in page

    assert env.post("admin", path, _form()).status_code == 303
    assert env.post("admin", f"{path}/test", {"activate": "on"}).status_code == 303
    _work(env)
    assert _state(env, connection_id) == ("enabled", "valid", None)
    tenant, party = env.people["admin"]
    tested = env.audit(tenant, "integration.connection.tested")
    assert [d["result"] for _, d in tested] == ["login_refused", "passed"]
    assert tested[-1][0] == str(party) and tested[-1][1]["turned_on"] is True

    assert env.post("admin", f"{path}/pause").status_code == 303
    assert _state(env, connection_id)[0] == "disabled"
    ((actor, _),) = env.audit(tenant, "integration.connection.paused")
    assert actor == str(party)


def test_a_connection_with_no_declared_flow_does_not_pass(env: Env) -> None:
    connection_id = _add(env, c_source_application="nobody_declares")
    assert env.post("admin", f"/connections/{connection_id}/test").status_code == 303
    _work(env)
    assert _state(env, connection_id)[2] == ["no_flow_declared"]


def test_a_changed_address_range_needs_the_password_again(env: Env) -> None:
    connection_id = _add(env)
    response = env.post(
        "admin",
        f"/connections/{connection_id}",
        _form(allowed_range="127.0.0.0/9", p_app_feed_key=""),
    )
    assert response.status_code == 200
    assert "Enter it again" in response.text
    ((count,),) = env.rows(
        "SELECT count(*) FROM mod_intg.tenant_connector_config_revisions "
        "WHERE installation_id = :i",
        i=connection_id,
    )
    assert count == 1


def _added(env: Env) -> list:
    return env.rows(
        "SELECT name, environment FROM mod_intg.tenant_connector_installations "
        "WHERE tenant_id = :t ORDER BY name",
        t=env.people["admin"][0],
    )


def test_what_a_connection_reaches_is_answered_when_added(env: Env) -> None:
    response = env.post("admin", "/connections/new", _form())
    assert response.status_code == 200 and "Choose one" in response.text
    assert _added(env) == []
    _add(env, name="Real", reaches="real")
    _add(env, name="Test", reaches="test")
    assert _added(env) == [("Real", "production"), ("Test", "test")]


def test_in_production_a_sent_answer_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "_production", [True])
    response = env.post("admin", "/connections/new", _form(reaches="test"))
    assert response.status_code == 200
    assert "said only when it is added" in response.text
    assert _added(env) == []
    response = env.post("admin", "/connections/new", _form())
    assert response.status_code == 303, response.text
    assert _added(env) == [("Other app", "production")]


def test_a_test_connection_keeps_what_it_was_said_about(env: Env) -> None:
    connection_id = _add(env, reaches="test")
    path = f"/connections/{connection_id}"
    for changes in (
        {"c_address": "127.0.0.2"},
        {"allowed_range": "127.0.0.0/9"},
    ):
        response = env.post("admin", path, _form(**changes))
        assert response.status_code == 200
        assert "added as a test one. Add a new connection" in response.text, changes
    response = env.post("admin", path, _form(p_app_feed_key=WRONG))
    assert response.status_code == 200
    assert "A new key is for the same account" in response.text
    response = env.post("admin", path, _form(c_timeout_seconds="20", p_app_feed_key=""))
    assert response.status_code == 303, response.text


def _no_network(*args: object, **kwargs: object) -> None:
    raise OSError("no network in this case")


@pytest.mark.parametrize("plugin", EVERY, ids=[p.manifest.connector_key for p in EVERY])
def test_every_connector_is_saved_tested_changed_and_switched_off(
    env: Env, monkeypatch: pytest.MonkeyPatch, plugin
) -> None:
    """A filled-in example of each installed connector's settings goes through
    the page; the test reaches nothing."""
    install_connector_source(lambda: ConnectorRegistry((plugin,)))
    manifest = plugin.manifest
    given = connector_forms.example(plugin, manifest.capabilities[0])
    passwords = {b.name: f"made-up-{b.name}-0001" for b in manifest.secrets_asked}
    form = {
        "kind": manifest.connector_key,
        "name": f"Every {manifest.connector_key}",
        **{f"c_{name}": value for name, value in given.items()},
        **{f"p_{name}": value for name, value in passwords.items()},
        "allowed_range": connector_forms.ALLOWED_RANGE,
    }
    reaches = {"reaches": "real"} if connections.asks_reaches(manifest) else {}

    added = env.post("admin", "/connections/new", {**form, **reaches})

    assert added.status_code == 303, added.text
    connection_id = uuid.UUID(added.headers["location"].rsplit("/", 1)[1])
    ((config, targets),) = env.rows(
        "SELECT r.config_json, r.network_targets_json "
        "FROM mod_intg.tenant_connector_installations i "
        "JOIN mod_intg.tenant_connector_config_revisions r "
        "ON r.id = i.current_config_revision_id WHERE i.id = :i",
        i=connection_id,
    )

    with monkeypatch.context() as cut:
        cut.setattr(socket.socket, "connect", _no_network)
        cut.setattr(socket, "create_connection", _no_network)
        cut.setattr(socket, "getaddrinfo", _no_network)
        said = connection_test.probe(
            plugin, (), config=config, targets=targets, secrets=passwords
        )

    # a code, "saved, not tested" or passed; only a list or a call waits for a
    # module to take it
    if said == "no_flow_declared":
        assert {m.value for m in plugin.modes} & {"poll", "ingress"}

    changed = {f"p_{name}": f"made-up-{name}-0002" for name in passwords}
    saved = env.post("admin", f"/connections/{connection_id}", {**form, **changed})
    assert saved.status_code == 303, saved.text
    assert env.post("admin", f"/connections/{connection_id}/pause").status_code == 303
    assert _state(env, connection_id)[0] == "disabled"
