"""The administrator's health page: declared lines only, marks made by a person.

The tasks and backup modules here are stand-ins: neither part is joined yet.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import app_health, outbox_event_types
from dotmac_kernel.app_health import (
    DEPLOYMENT,
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthAction,
    HealthLine,
    HealthSection,
    health_sections,
    read_deployment_sections,
    read_sections,
)
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.config import settings as kernel_settings
from dotmac_kernel.deps import get_db, get_platform_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import (
    AuthSession,
    Party,
    PartyRoleGrant,
    Role,
    Tenant,
)
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.monitoring import MonitoringSettings
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.security import hash_token, issue_access_token
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.tenancy import bind_single_tenant, clear_single_tenant_binding
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    LocalizedText,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
    WebSurfaceRegistry,
)
from dotmac_staff_workspace import module as staff_workspace_module
from dotmac_staff_workspace.access.web import template_dir as access_template_dir
from dotmac_staff_workspace.signin.web import template_dir as signin_template_dir
from dotmac_staff_workspace.web import template_dir
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assembly import assembly

RUN = "4b0f6f0e-0000-4000-8000-000000000001"


class Tasks:
    """Shaped like `tasks.list_unknown_outcomes` and `mark_outcome_checked`."""

    def __init__(self) -> None:
        self.unchecked = {RUN: "billing.close_period"}
        self.checked: list[tuple[object, str, str]] = []

    def read(self, context):
        return [
            HealthLine(name, "outcome unknown", UNKNOWN, ref=run_id)
            for run_id, name in self.unchecked.items()
        ]

    def check(self, context, ref: str, person: str) -> str:
        if ref not in self.unchecked:
            raise LookupError(ref)
        name = self.unchecked.pop(ref)
        self.checked.append((context.tenant_id, ref, person))
        return f"{name} queued 2026-12-20 01:00 UTC"


def _broken(context):
    raise RuntimeError("password=hunter2")


def _stand_ins(tasks: Tasks) -> tuple[ModuleManifest, ...]:
    def text(value: str) -> LocalizedText:
        return LocalizedText(f"stand_in.{value.lower().replace(' ', '_')}", value)

    return (
        ModuleManifest(
            code="stand_in_tasks",
            version="1",
            health_sections=(
                HealthSection(
                    "stand_in_tasks.unknown",
                    text("Runs to check"),
                    tasks.read,
                    action=HealthAction(text("Checked"), tasks.check),
                ),
            ),
        ),
        ModuleManifest(
            code="stand_in_backup",
            version="1",
            health_sections=(
                HealthSection(
                    "stand_in_backup.shared",
                    text("Whole installation"),
                    lambda context: [HealthLine("shared line", "seen", WORKING)],
                    scope=DEPLOYMENT,
                ),
                HealthSection("stand_in_backup.broken", text("Broken part"), _broken),
            ),
        ),
    )


def _app_of(manifests, db: Session | None = None, **settings: object) -> FastAPI:
    """An app with the kernel's own registry of `manifests`."""
    app = FastAPI()
    app.state.module_registry = ModuleRegistry(manifests)
    app.state.module_inventory = [
        SimpleNamespace(code=manifest.code, enabled=True) for manifest in manifests
    ]
    _use(app, db, **settings)
    return app


def _use(app: FastAPI, db: Session | None, **settings: object) -> None:
    app.state.monitoring_settings = MonitoringSettings(
        service_name="svc",
        **settings,  # type: ignore[arg-type]
    )
    lock = threading.Lock()

    @contextmanager
    def sessions(scope: str, tenant_id: object) -> Generator[Session, None, None]:
        # One session for all the reading threads of a test, one at a time.
        with lock:
            yield db  # type: ignore[misc]

    app.state.health_sessions = sessions


@pytest.fixture(autouse=True)
def _tenancy():
    clear_single_tenant_binding()
    yield
    clear_single_tenant_binding()


def _declare(monkeypatch, mode: str | None) -> None:
    fields = set(kernel_settings.model_fields_set) - {"tenancy"}
    if mode is not None:
        monkeypatch.setattr(kernel_settings, "tenancy", mode)
        fields.add("tenancy")
    monkeypatch.setattr(kernel_settings, "__pydantic_fields_set__", fields)


def _client(
    db: Session, tenant: Tenant, tasks: Tasks, *, bound: bool = True
) -> TestClient:
    if bound:
        bind_single_tenant(tenant.slug, tenant.id)
    manifests = (
        ModuleManifest(
            code="portal_access",
            version="1",
            permissions=(PermissionSpec("web.portal.staff.access"),),
        ),
        staff_workspace_module,
    )
    stand_ins = _stand_ins(tasks)
    app = _app_of((*manifests, *stand_ins), db)
    compose_templates(
        assembly_dir=assembly.assembly_template_dir,
        packaged_dirs=assembly.packaged_template_dirs,
        namespaced_dirs={
            "staff_workspace": template_dir(),
            "staff_auth": signin_template_dir(),
            "access_admin": access_template_dir(),
        },
    )
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware, enabled=False, secret="health-test-csrf-not-a-secret"
    )
    install_permissions(PermissionCatalogue.from_manifests(manifests))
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
                entry_routes=(
                    WebRouteRef("staff_workspace", "signin", "login_page"),
                    WebRouteRef("staff_workspace", "signin", "login_submit"),
                    WebRouteRef("staff_workspace", "signin", "logout"),
                ),
                login_route=WebRouteRef("staff_workspace", "signin", "login_page"),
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
    mount_web_surfaces(
        app,
        registry=registry,
        enabled_modules=frozenset(manifest.code for manifest in manifests),
    )

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant
        return await call_next(request)

    def _db() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_platform_db] = _db
    return TestClient(app)


def _cookie(db: Session, tenant: Tenant, party: Party, role: str) -> str:
    row = Role(tenant_id=tenant.id, slug=role, name=role)
    db.add(row)
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=row.id))
    token, expires_at = issue_access_token(party.id, tenant.id)
    db.add(
        AuthSession(
            tenant_id=tenant.id,
            party_id=party.id,
            token_hash=hash_token(token),
            expires_at=expires_at,
        )
    )
    db.flush()
    return token


@pytest.fixture()
def tasks() -> Tasks:
    return Tasks()


def test_the_page_shows_every_declared_line(db, tenant_row, party_row, tasks):
    client = _client(db, tenant_row, tasks)
    client.cookies.set("access_token", _cookie(db, tenant_row, party_row, "admin"))
    db.add(
        OutboxEvent(
            tenant_id=tenant_row.id, event_type="a.b", payload={}, status="dead"
        )
    )
    db.flush()

    page = client.get("/admin/app-health")

    assert page.status_code == 200
    for shown in (
        "Messages",
        "given_up",
        "Not working",
        "Not known",
        "Runs to check",
        "billing.close_period",
        "Backups",
        "not set up",
        "shared line",
        "Broken part",
        "RuntimeError",
        "Checked",
    ):
        assert shown in page.text, shown
    assert "hunter2" not in page.text


def test_a_person_marks_a_run_checked_and_it_is_recorded(
    db, tenant_row, party_row, tasks
):
    client = _client(db, tenant_row, tasks)
    client.cookies.set("access_token", _cookie(db, tenant_row, party_row, "admin"))
    form = {"section": "stand_in_tasks.unknown", "ref": RUN}

    answer = client.post("/admin/app-health", data=form, follow_redirects=False)

    assert answer.status_code == 303
    assert tasks.checked == [(tenant_row.id, RUN, str(party_row.id))]
    recorded = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "staff_workspace.health.mark")
    ).one()
    assert recorded.entity_id == RUN
    assert recorded.details["subject"] == (
        "billing.close_period queued 2026-12-20 01:00 UTC"
    )
    # Gone, so a second mark is refused and nothing more is recorded.
    again = client.post("/admin/app-health", data=form, follow_redirects=False)
    assert again.status_code == 404


@pytest.mark.parametrize(
    "form",
    [
        {"section": "kernel.messages", "ref": RUN},
        {"section": "nothing.here", "ref": RUN},
    ],
)
def test_a_line_without_a_mark_cannot_be_marked(db, tenant_row, party_row, tasks, form):
    client = _client(db, tenant_row, tasks)
    client.cookies.set("access_token", _cookie(db, tenant_row, party_row, "admin"))

    answer = client.post("/admin/app-health", data=form, follow_redirects=False)

    assert answer.status_code == 404
    assert tasks.checked == []


def test_only_the_administrator_sees_or_marks(db, tenant_row, party_row, tasks):
    client = _client(db, tenant_row, tasks)
    client.cookies.set("access_token", _cookie(db, tenant_row, party_row, "agent"))

    assert client.get("/admin/app-health").status_code == 403
    form = {"section": "stand_in_tasks.unknown", "ref": RUN}
    assert client.post("/admin/app-health", data=form).status_code == 403
    assert tasks.checked == []


@pytest.mark.parametrize(
    ("mode", "word"),
    [("multi", "Platform operator"), (None, "Tenancy not declared")],
)
def test_who_sees_the_installation_follows_the_declared_tenancy(
    db, tenant_row, party_row, tasks, monkeypatch, mode, word
):
    # Only one organisation exists: the count decides nothing.
    _declare(monkeypatch, mode)
    client = _client(db, tenant_row, tasks, bound=False)
    client.cookies.set("access_token", _cookie(db, tenant_row, party_row, "admin"))

    page = client.get("/admin/app-health").text

    for shown in ("Whole installation", "Parts", word, "billing.close_period"):
        assert shown in page, shown
    assert "shared line" not in page
    form = {"section": "kernel.backups", "ref": "x"}
    assert client.post("/admin/app-health", data=form).status_code == 404


def test_the_operator_reads_only_where_the_tenancy_is_declared(monkeypatch):
    app = _app_of((), None)
    _declare(monkeypatch, None)
    assert {r.elsewhere for r in read_deployment_sections(app)} == {"undeclared"}
    _declare(monkeypatch, "multi")
    assert {r.elsewhere for r in read_deployment_sections(app)} == {""}


def test_a_bound_organisation_is_the_only_one_that_reads_the_installation(
    db, tenant_row
):
    bind_single_tenant("someone-else", uuid4())

    read = read_sections(_app_of((), db), tenant_row.id)

    hidden = {r.section.code for r in read if r.elsewhere}
    assert hidden == {"kernel.parts", "kernel.database", "kernel.backups"}


def _messages(db, tenant_id):
    sections = read_sections(_app_of((), db), tenant_id)
    lines = next(s for s in sections if s.section.code == "kernel.messages").lines
    return {line.name: (line.value, line.state) for line in lines}


def _event(db, tenant_id, status="pending", **values: object) -> None:
    db.add(
        OutboxEvent(
            tenant_id=tenant_id,
            event_type="a.b",
            payload={},
            status=status,
            **values,
        )
    )
    db.flush()


def test_with_no_sign_of_the_relay_messages_are_not_known(db, tenant_row):
    assert _messages(db, tenant_row.id) == {
        "waiting": ("0", UNKNOWN),
        "failing": ("0", UNKNOWN),
        "held_failing": ("0", UNKNOWN),
        "given_up": ("0", UNKNOWN),
        "left_by_a_person": ("0", UNKNOWN),
    }


def test_a_recent_delivery_shows_the_relay_working(db, tenant_row):
    _event(db, tenant_row.id, "sent", sent_at=datetime.now(UTC))
    _event(db, uuid4(), "dead", attempts=9)

    assert _messages(db, tenant_row.id) == {
        "waiting": ("0", WORKING),
        "failing": ("0", WORKING),
        "held_failing": ("0", WORKING),
        "given_up": ("0", WORKING),
        "left_by_a_person": ("0", WORKING),
    }


def test_an_event_waiting_too_long_shows_a_stopped_relay(db, tenant_row):
    old = datetime.now(UTC) - timedelta(days=3)
    _event(db, tenant_row.id, created_at=old, available_at=old)
    _event(db, tenant_row.id, "sent", sent_at=datetime.now(UTC))

    assert _messages(db, tenant_row.id)["waiting"] == ("1", NOT_WORKING)


def test_a_failing_and_a_given_up_message_are_not_working(db, tenant_row):
    _event(db, tenant_row.id, attempts=2)
    _event(db, tenant_row.id, "dead")

    read = _messages(db, tenant_row.id)

    assert read["failing"] == ("1", NOT_WORKING)
    assert read["given_up"] == ("1", NOT_WORKING)


def _status_file(tmp_path, *, checked: float, problems=(), **options):
    from dotmac_deployment_foundation.backup_health import (
        DatasetHealth,
        write_reports,
    )

    path = tmp_path / "backup-status.json"
    write_reports(
        [DatasetHealth("database", tuple(problems), age_seconds=3600)],
        product="app",
        environment="test",
        status_file=path,
        clock=lambda: checked,
        **options,
    )
    return str(path)


@pytest.mark.parametrize(
    ("behind", "problems", "state", "dated"),
    [
        (0, (), WORKING, True),
        (0, ("late",), NOT_WORKING, True),
        (0, ("damaged",), NOT_WORKING, False),
        (3 * 86400, (), UNKNOWN, True),
    ],
)
def test_backups_are_read_from_the_checkers_own_file(
    tmp_path, db, tenant_row, behind, problems, state, dated
):
    checked = time.time() - behind
    path = _status_file(tmp_path, checked=checked, problems=problems)
    bind_single_tenant(tenant_row.slug, tenant_row.id)
    app = _app_of((), db, backup_status_file=path)

    read = read_sections(app, tenant_row.id)
    (line,) = next(r for r in read if r.section.code == "kernel.backups").lines

    assert (line.name, line.state) == ("database", state)
    assert line.value == ", ".join(problems)
    if dated:
        assert line.since is not None
        assert abs(line.since.timestamp() - (int(checked) - 3600)) < 2
    else:
        assert line.since is None


@pytest.mark.parametrize(
    ("problems", "outside", "state"),
    [
        ((), False, WORKING),
        ((), True, UNKNOWN),
        (("held:files-outside:2",), True, NOT_WORKING),
    ],
)
def test_a_backups_line_says_which_files_it_does_not_hold(
    tmp_path, db, tenant_row, problems, outside, state
):
    path = _status_file(tmp_path, checked=time.time(), problems=problems)
    status = json.loads(Path(path).read_text())
    status["files"] = {"database": {"said": "database only", "outside": outside}}
    Path(path).write_text(json.dumps(status))
    bind_single_tenant(tenant_row.slug, tenant_row.id)
    app = _app_of((), db, backup_status_file=path)

    read = read_sections(app, tenant_row.id)
    (line,) = next(r for r in read if r.section.code == "kernel.backups").lines

    assert line.state == state
    assert line.value == "; ".join([*problems, "database only"])


def test_a_part_that_does_not_answer_is_not_known_and_holds_nothing_up(tenant_row):
    release = threading.Event()

    def hang(context):
        release.wait(30)
        return []

    slow = ModuleManifest(
        code="slow",
        version="1",
        health_sections=tuple(
            HealthSection(f"slow.{n}", LocalizedText(f"slow.{n}", "Slow"), hang)
            for n in range(3)
        ),
    )
    app = _app_of((slow,), None, health_section_timeout_seconds=0.3)

    @contextmanager
    def own(scope, tenant_id):
        yield SimpleNamespace(
            get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="other"))
        )

    app.state.health_sessions = own
    try:
        started = time.monotonic()
        read = read_sections(app, tenant_row.id)
        again = read_sections(app, tenant_row.id)
        took = time.monotonic() - started
        waiting = [t for t in threading.enumerate() if t.name == "health-section"]
    finally:
        release.set()

    assert took < 1.5
    slow_lines = [r.lines for r in (*read, *again) if r.section.code.startswith("slow")]
    assert all(line.state == UNKNOWN for lines in slow_lines for line in lines)
    assert len([t for t in waiting if t.is_alive()]) <= 3 + 1


def test_an_app_without_a_module_registry_is_told_so(tenant_row, db):
    app = FastAPI()
    _use(app, db)

    read = read_sections(app, tenant_row.id)

    (line,) = next(r for r in read if r.section.code == "kernel.modules").lines
    assert line.state == UNKNOWN


def test_the_reference_assembly_is_read_with_its_own_registry(db, tenant_row):
    from app.main import app as reference

    codes = [section.code for _, section in health_sections(reference)]

    assert {"kernel.parts", "kernel.backups", "kernel.messages"} <= set(codes)
    assert "kernel.modules" not in codes


def test_two_sections_with_one_code_are_refused():
    section = HealthSection("same", LocalizedText("same", "Same"), lambda c: [])
    two = tuple(
        ModuleManifest(code=code, version="1", health_sections=(section,))
        for code in ("one", "two")
    )
    with pytest.raises(ValueError, match="one code"):
        health_sections(_app_of(two))


def test_the_integrator_declares_its_connections():
    from dotmac_integration.health import CONNECTIONS
    from dotmac_integration.manifest import module

    assert CONNECTIONS in module.health_sections
    assert CONNECTIONS.scope == DEPLOYMENT


def test_a_call_succeeds_where_the_app_owns_the_metrics_name(monkeypatch):
    prometheus = pytest.importorskip("prometheus_client")
    from dotmac_kernel.monitoring import metrics, outbound

    name = "integration_requests_total"
    monkeypatch.setattr(metrics, "_metrics", {})
    monkeypatch.setattr(outbound, "_enabled", True, raising=False)
    try:
        own = prometheus.Counter(name, "the app's", ("x",))
    except ValueError:
        own = None
    try:
        outbound.enable_outbound_metrics(True)
        with outbound.outbound_call("paystack"):
            answered = True
    finally:
        outbound.enable_outbound_metrics(False)
        if own is not None:
            prometheus.REGISTRY.unregister(own)
    assert answered


# --- the reviewer's four cases ----------------------------------------------


def _section(code: str, read) -> ModuleManifest:
    return ModuleManifest(
        code=code,
        version="1",
        health_sections=(
            HealthSection(f"{code}.part", LocalizedText(f"{code}.part", code), read),
        ),
    )


def _lines(read, code: str):
    return next(r for r in read if r.section.code == f"{code}.part").lines


def test_hanging_sections_of_many_organisations_hold_two_connections(db) -> None:
    release, held, most = threading.Event(), [0], [0]
    guard = threading.Lock()

    def hang(context):
        context.db.execute(select(1))
        release.wait(30)
        return []

    @contextmanager
    def sessions(scope, tenant_id):
        with guard:
            held[0] += 1
            most[0] = max(most[0], held[0])
        try:
            yield SimpleNamespace(
                execute=lambda *a, **k: None,
                get_bind=lambda: SimpleNamespace(
                    dialect=SimpleNamespace(name="sqlite")
                ),
            )
        finally:
            with guard:
                held[0] -= 1

    app = _app_of((_section("waits", hang),), None, health_section_timeout_seconds=0.2)
    app.state.health_sessions = sessions
    try:
        answers = [_lines(read_sections(app, uuid4()), "waits") for _ in range(15)]
        assert most[0] == 2
        assert {line.state for (line,) in answers} == {UNKNOWN}
        assert answers[-1][0].value == "no free connection"
    finally:
        release.set()


@pytest.mark.parametrize(
    "wrong",
    [
        "a text",
        {"name": "x"},
        None,
        [HealthLine("run", "x", WORKING, since="2026-12-20")],  # type: ignore[arg-type]
        [HealthLine("run", 5)],  # type: ignore[arg-type]
    ],
)
def test_a_section_with_wrong_data_is_not_known_alone(db, tenant_row, wrong) -> None:
    bind_single_tenant(tenant_row.slug, tenant_row.id)
    app = _app_of(
        (
            _section("wrong", lambda context: wrong),
            _section("right", lambda context: [HealthLine("fine", "", WORKING)]),
        ),
        db,
    )

    read = read_sections(app, tenant_row.id)

    (line,) = _lines(read, "wrong")
    assert (line.name, line.state) == ("read", UNKNOWN)
    assert _lines(read, "right")[0].state == WORKING


@pytest.mark.parametrize(
    ("ahead", "state"),
    [(timedelta(seconds=60), WORKING), (timedelta(days=30), UNKNOWN)],
)
def test_a_time_in_the_future_is_not_a_sign_of_life(
    db, tenant_row, ahead, state
) -> None:
    bind_single_tenant(tenant_row.slug, tenant_row.id)
    at = datetime.now(UTC) + ahead

    def read(context):
        return [
            HealthLine("said", "", WORKING, since=at),
            HealthLine("sign", "", WORKING if context.fresh(at) else UNKNOWN),
        ]

    app = _app_of((_section("clock", read),), db)

    assert {
        line.state for line in _lines(read_sections(app, tenant_row.id), "clock")
    } == {state}


@pytest.mark.parametrize(
    ("interval", "age", "well"),
    [(3600, 5400, True), (3600, 9000, False), (600, 1500, False), (600, 900, True)],
)
def test_the_page_and_the_alarm_read_one_limit(
    tmp_path, db, tenant_row, interval, age, well
) -> None:
    from dotmac_deployment_foundation.backup_health import backup_is_well

    path = _status_file(
        tmp_path, checked=time.time() - age, check_interval_seconds=interval
    )
    bind_single_tenant(tenant_row.slug, tenant_row.id)
    app = _app_of((), db, backup_status_file=path)

    read = read_sections(app, tenant_row.id)
    (line,) = next(r for r in read if r.section.code == "kernel.backups").lines

    assert backup_is_well(path) is well
    assert line.state == (WORKING if well else UNKNOWN)


def test_what_a_person_left_is_shown_apart_and_not_as_open(db, tenant_row):
    _event(db, tenant_row.id, "dead", last_error="closed: not wanted")

    read = _messages(db, tenant_row.id)

    assert read["given_up"][0] == "0"
    assert read["left_by_a_person"][0] == "1"


_POSTED = "billing.posting.made"
_CANCELLED = "sales.order.cancelled.v1"


def _heard_messages(db, tenant_id, monkeypatch, *heard):
    """The messages part of an app whose running modules hear ``heard``."""
    monkeypatch.setattr(
        outbox_event_types,
        "_active_registry",
        outbox_event_types.OutboxEventTypeRegistry(
            [("billing", _POSTED), ("sales", _CANCELLED)]
        ),
    )
    app = _app_of((), db)
    app.state.module_registry = SimpleNamespace(
        event_handlers=lambda _off: tuple(
            ("heard", SimpleNamespace(event_type=kind)) for kind in heard
        )
    )
    lines = app_health._messages(app_health.HealthContext(app, db, tenant_id))
    return {line.name: (line.value, line.state) for line in lines}


@pytest.mark.parametrize(
    ("waiting", "said"),
    [(_POSTED, ("0", WORKING)), (_CANCELLED, ("1", NOT_WORKING))],
)
def test_only_an_event_somebody_hears_shows_a_stopped_relay(
    db, tenant_row, monkeypatch, waiting, said
):
    old = datetime.now(UTC) - timedelta(days=1)
    db.add(
        OutboxEvent(
            tenant_id=tenant_row.id,
            event_type=waiting,
            payload={},
            status="pending",
            created_at=old,
            available_at=old,
        )
    )
    _event(db, tenant_row.id, "sent", sent_at=datetime.now(UTC))

    read = _heard_messages(db, tenant_row.id, monkeypatch, _CANCELLED)

    assert read["waiting"] == said


def test_what_the_relay_closed_was_not_left_by_a_person(db, tenant_row):
    _event(db, tenant_row.id, "dead", last_error="closed: nobody listens to this")
    _event(db, tenant_row.id, "dead", last_error="closed: not wanted")

    read = _messages(db, tenant_row.id)

    assert read["given_up"][0] == "0"
    assert read["left_by_a_person"][0] == "1"
