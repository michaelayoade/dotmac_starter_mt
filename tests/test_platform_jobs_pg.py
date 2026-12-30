"""Jobs without an organisation: the runner against real PostgreSQL."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import dotmac_durable_timers.execution as execution_module
import pytest
from dotmac_durable_timers import admin, tasks
from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.execution import install_job_specs
from dotmac_durable_timers.jobs import JOB_DUE_EVENT, JobCatalogue
from dotmac_durable_timers.limits import Lane, RunnerSettings
from dotmac_durable_timers.models import PlatformJobState, PlatformTaskRun, TaskRun
from dotmac_durable_timers.planes import PLATFORM
from dotmac_durable_timers.rolecheck import RoleSplitError, verify_platform_split
from dotmac_durable_timers.run import child_environment, parent_url
from dotmac_durable_timers.runner import JobRunner
from dotmac_durable_timers.supervisor import ChildProcess, Supervisor
from dotmac_integration import HeldCall
from dotmac_integration.manifest import module as integration_module
from dotmac_kernel import create_app
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.messaging import platform_worker
from dotmac_kernel.messaging.models import PlatformOutboxEvent
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.models_platform import PlatformAdmin, PlatformAuditEvent
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.platform_auth import require_platform_web_auth
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    install_setting_domains,
)
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.source_applications import install_host_application
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import ProgrammingError

from tests import platform_job_probe as probe
from tests import test_durable_timers_isolation as isolation
from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    scratch,
)
from tests.unit import test_integration_ingress as edge

SOURCE = "dotmac_starter_mt"
NOW_SETTINGS = RunnerSettings(
    lanes={"default": Lane(slots=2), "jobs": Lane(slots=2)},
    total_slots=2,
    renew_seconds=0.5,
    abandon_seconds=4,
    lease_seconds=8,
    recover_seconds=0.5,
    claim_stale_seconds=3,
)


INTEGRATION_VERSIONS = (
    Path(__file__).resolve().parent.parent
    / "packages/dotmac-integration/src/dotmac_integration/migrations/versions"
)


@pytest.fixture(autouse=True)
def _vocabulary(kept_catalogues: None) -> Iterator[None]:
    job_specs = dict(execution_module._job_specs)
    manifests = [probe.timers_module, probe.probe_module]
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_host_application(SOURCE)
    yield
    execution_module._job_specs.clear()
    execution_module._job_specs.update(job_specs)


class Sink:
    def __init__(self) -> None:
        self.dead: list = []

    def job_dead_lettered(self, dead_letter) -> None:
        self.dead.append(dead_letter)


class World:
    def __init__(self, urls: dict[str, str], load: str = "assembly") -> None:
        self.urls = urls
        spec = getattr(probe, load)()
        self.runtime = DatabaseRuntime.from_urls(
            database_url=parent_url(urls["tenant"]),
            platform_database_url=parent_url(urls["platform"]),
        )
        self.dispatcher = DatabaseRuntime.from_urls(
            database_url=parent_url(urls["dispatcher"])
        )
        self.platform_dispatcher = DatabaseRuntime.from_urls(
            database_url=parent_url(urls["platform_dispatcher"])
        )
        self.tenant = _make_tenant(urls["admin"])
        registry = ModuleRegistry(spec.modules)
        self.catalogue = JobCatalogue.from_registry(
            registry, module_planes=spec.module_planes
        )
        install_job_specs({e.key: e.spec for e in self.catalogue.entries()})
        self.sink = Sink()
        self.supervisor = Supervisor(
            tenant_runtime=self.runtime,
            dispatcher_session_factory=self.dispatcher.session_factory,
            platform_dispatcher_session_factory=(
                self.platform_dispatcher.session_factory
            ),
            child_env=child_environment(os.environ),
            child_load={
                "assembly": f"tests.platform_job_probe:{load}",
                "source_application": SOURCE,
                "database_url": urls["tenant"],
            },
            platform_child_load={
                "assembly": f"tests.platform_job_probe:{load}",
                "source_application": SOURCE,
                "database_url": urls["platform"],
                "platform_database_url": urls["platform"],
            },
            settings_provider=lambda: NOW_SETTINGS,
            declared_lanes=("default", "jobs"),
            health_sink=self.sink,
            runner_name="platform-test",
        )

    def runner(self, *, platform: bool = True) -> JobRunner:
        clock = self.now
        return JobRunner(
            catalogue=self.catalogue,
            transport=JobDispatchTransport(
                catalogue=self.catalogue, health=self.sink, clock=clock
            ),
            dispatcher_session_factory=self.dispatcher.session_factory,
            platform_dispatcher_session_factory=(
                self.platform_dispatcher.session_factory if platform else None
            ),
            tenant_runtime=self.runtime,
            worker_id="platform-test",
            clock=clock,
        )

    def now(self):
        with self.runtime.platform_session() as db:
            return db.execute(text("SELECT clock_timestamp()")).scalar_one()

    def fire(self, code: str) -> None:
        """Due now rather than one interval after arming."""
        entry = self.catalogue.get("integration", code)
        assert entry is not None
        with self.runtime.platform_session() as db:
            admin.run_now(db, tenant_id=PLATFORM, entry=entry, now=self.now())

    def drive(self, until: Callable[[], bool], seconds: float = 40) -> None:
        runner = self.runner()
        deadline = time.monotonic() + seconds
        while not until():
            before = time.monotonic()
            assert before < deadline, self.states()
            runner.drain_once()
            self.supervisor.step(0.05)
            # Starting a child has a limit of its own and depends on the machine.
            if any(not slot.ready for slot in self.supervisor._slots):
                deadline += time.monotonic() - before

    def read(self, statement):
        with self.runtime.platform_session() as db:
            found = list(db.scalars(statement))
            db.expunge_all()
        return found

    def runs(self, code: str) -> list:
        return self.read(
            select(PlatformTaskRun).where(PlatformTaskRun.task_code == code)
        )

    def states(self) -> list[tuple]:
        return [
            (r.task_code, r.status, r.attempt, r.crash_count, r.last_error_type)
            for r in self.read(select(PlatformTaskRun))
        ]

    def effects(self, code: str) -> list[str]:
        return [
            found
            for found in self.read(
                select(PlatformAuditEvent.entity_id).where(
                    PlatformAuditEvent.entity_type == "effect"
                )
            )
            if f":{code}:" in found
        ]

    def ended(self, *codes: str) -> Callable[[], bool]:
        return lambda: all(
            [r.status for r in self.runs(c)] in (["succeeded"], ["failed"])
            for c in codes
        )

    def close(self) -> None:
        for slot in list(self.supervisor._slots):
            slot.child.kill()
        for runtime in (self.runtime, self.dispatcher, self.platform_dispatcher):
            runtime.engine.dispose()
            runtime.platform_engine.dispose()


@pytest.fixture
def world(scratch: dict[str, str]) -> Iterator[World]:  # noqa: F811
    made = World(scratch)
    yield made
    made.close()


def test_a_due_platform_job_runs_once_and_is_armed_again(world: World) -> None:
    runner = world.runner()
    runner.reconcile()
    world.fire("beat")
    world.drive(world.ended("beat"))
    runner.reconcile()
    for _ in range(3):
        runner.drain_once()
        world.supervisor.step(0.1)
    assert [r.status for r in world.runs("beat")] == ["succeeded"]
    assert len(world.effects("beat")) == 1
    with world.runtime.platform_session() as db:
        views = {
            v.job_code: v
            for v in admin.list_jobs(db, tenant_id=PLATFORM, catalogue=world.catalogue)
        }
    assert views["beat"].last_outcome == "ok"
    assert views["beat"].next_due_at is not None


def test_without_a_platform_dispatcher_nothing_of_the_platform_moves(
    world: World,
) -> None:
    runner = world.runner(platform=False)
    runner.reconcile()
    runner.drain_once()
    assert world.read(select(PlatformOutboxEvent.id)) == []
    assert world.read(select(PlatformJobState.id)) == []


def test_a_failing_platform_job_is_tried_again_and_shown(world: World) -> None:
    world.fire("flaky")
    world.drive(world.ended("flaky"))
    (run,) = world.runs("flaky")
    assert (run.status, run.attempt, run.crash_count) == ("succeeded", 2, 0)
    # The first attempt's effect was rolled back with it.
    assert len(world.effects("flaky")) == 1
    with world.runtime.platform_session() as db:
        shown = tasks.list_runs(db, tenant_id=PLATFORM, task="integration:flaky")
    assert [s.attempt for s in shown] == [2]


def test_a_platform_job_killed_halfway_repeats_without_a_second_effect(
    world: World,
) -> None:
    world.fire("halfway")
    world.drive(world.ended("halfway"), seconds=60)
    (run,) = world.runs("halfway")
    assert (run.status, run.crash_count) == ("succeeded", 1)
    assert len(world.effects("halfway")) == 1


def test_an_unknown_platform_job_is_kept_and_shown(world: World) -> None:
    with world.runtime.platform_session() as db:
        queued = tasks.queue_job_run(
            db,
            tenant_id=PLATFORM,
            module_code="integration",
            job_code="nobody",
            lane="jobs",
            args={},
        )
    world.drive(lambda: world.runs("nobody")[0].refused_since is not None)
    (run,) = world.runs("nobody")
    assert (run.id, run.status, run.last_error_type) == (
        queued,
        "waiting" if run.status == "waiting" else "queued",
        "UnknownTask",
    )


def test_an_event_for_an_unknown_platform_job_is_kept_and_recorded(
    world: World,
) -> None:
    with world.runtime.platform_session() as db:
        db.add(
            PlatformOutboxEvent(
                event_type=JOB_DUE_EVENT, payload={"nothing": "known"}, status="pending"
            )
        )
    world.runner().drain_once()
    assert world.read(select(PlatformOutboxEvent.status)) == ["dead"]
    assert world.read(
        select(PlatformAuditEvent.action).where(PlatformAuditEvent.entity_type == "job")
    ) == ["durable_timers.job.dead_letter"]
    assert [d.tenant_id for d in world.sink.dead] == [None]


def test_an_organisations_login_sees_and_runs_nothing_of_the_platform(
    world: World,
) -> None:
    refused = (
        "SELECT * FROM mod_timers.platform_task_runs",
        "SELECT * FROM mod_timers.platform_job_states",
        "SELECT * FROM public.platform_outbox_events",
        "SELECT * FROM public.claim_platform_outbox_batch_by_type("
        "'x', 1, 60, ARRAY['durable_timers.job_due.v1'])",
    )
    for role in ("tenant", "dispatcher"):
        engine = create_engine(world.urls[role])
        for statement in refused:
            with engine.connect() as connection, pytest.raises(ProgrammingError):
                connection.execute(text(statement))
        engine.dispose()
    # The platform's dispatcher claims and reads nothing.
    engine = create_engine(world.urls["platform_dispatcher"])
    with engine.connect() as connection, pytest.raises(ProgrammingError):
        connection.execute(text(refused[0]))
    engine.dispose()
    # An organisation's row naming a platform job is not run.
    with world.runtime.tenant_session(world.tenant) as db:
        tasks.queue_job_run(
            db,
            tenant_id=world.tenant,
            module_code="integration",
            job_code="beat",
            lane="jobs",
            args={},
        )

    def refused_run() -> bool:
        with world.runtime.tenant_session(world.tenant) as db:
            return db.scalar(select(TaskRun.last_error_type)) == "UnknownTask"

    world.drive(refused_run)
    assert world.effects("beat") == []


def test_the_platform_roles_are_checked(world: World) -> None:
    good = {
        "platform_factory": world.runtime.platform_session_factory,
        "dispatcher_factory": world.platform_dispatcher.session_factory,
        "tenant_factory": world.runtime.session_factory,
    }
    verify_platform_split(**good)
    for wrong in (
        {"dispatcher_factory": world.dispatcher.session_factory},
        {"platform_factory": world.runtime.session_factory},
    ):
        with pytest.raises(RoleSplitError):
            verify_platform_split(**{**good, **wrong})


@pytest.mark.parametrize("table", ["platform_task_runs", "platform_job_states"])
def test_the_start_check_refuses_a_database_without_the_platform_tables(
    world: World, table: str
) -> None:
    """The platform plane chosen after the migration had run without it."""
    check = {
        "platform_factory": world.runtime.platform_session_factory,
        "dispatcher_factory": world.platform_dispatcher.session_factory,
        "tenant_factory": world.runtime.session_factory,
    }
    admin_engine = create_engine(world.urls["admin"], isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as connection:
        for grant in ("USAGE ON SCHEMA mod_timers", f"SELECT ON mod_timers.{table}"):
            connection.execute(text(f"GRANT {grant} TO platform_outbox_dispatcher"))
        with pytest.raises(RoleSplitError, match=f"can read mod_timers.{table}"):
            verify_platform_split(**check)
        connection.execute(text(f"ALTER TABLE mod_timers.{table} RENAME TO gone"))
    admin_engine.dispose()
    with pytest.raises(RoleSplitError, match=f"no usable mod_timers.{table}"):
        verify_platform_split(**check)


def test_a_task_is_never_queued_on_the_platform(world: World) -> None:
    with world.runtime.platform_session() as db, pytest.raises(tasks.TaskError):
        tasks.enqueue_task(db, tenant_id=PLATFORM, task="a:b", args={})
    assert uuid.UUID(int=0) == PLATFORM


def test_a_platform_job_is_paused_and_resumed_only_from_the_platform(
    world: World,
) -> None:
    entry = world.catalogue.get("integration", "beat")
    assert entry is not None
    with world.runtime.platform_session() as db:
        now = world.now()
        admin.pause(db, tenant_id=PLATFORM, entry=entry, now=now, actor="operator")
        assert admin.resume(db, tenant_id=PLATFORM, entry=entry, now=now)
    with world.runtime.tenant_session(world.tenant) as db:
        with pytest.raises(NotFoundError):
            admin.pause(
                db, tenant_id=world.tenant, entry=entry, now=world.now(), actor="a"
            )


def test_the_operator_screens_show_and_stop_platform_jobs(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda *args: None)
    world.fire("beat")
    world.drive(world.ended("beat"))
    with world.runtime.platform_session() as db:
        operator = PlatformAdmin(email="operator@example.test", password_hash="x")
        db.add(operator)
        db.flush()
        operator_id = operator.id

    def platform_db():
        with world.runtime.platform_session() as db:
            yield db

    app = create_app(probe.web_assembly())
    app.dependency_overrides[get_platform_db] = platform_db
    paused = select(PlatformJobState.paused).where(PlatformJobState.job_code == "beat")
    with TestClient(
        app,
        base_url=f"http://{settings.platform_root_domain}",
        follow_redirects=False,
    ) as client:
        assert client.get("/platform/jobs").status_code in (302, 303)
        app.dependency_overrides[require_platform_web_auth] = lambda: SimpleNamespace(
            id=operator_id
        )
        page = client.get("/platform/jobs")
        assert page.status_code == 200
        assert "integration:beat" in page.text
        runs = client.get("/platform/jobs/runs")
        assert runs.status_code == 200
        assert "integration:beat" in runs.text
        pause = "/platform/jobs/integration/beat/pause"
        assert client.post(pause).status_code == 403
        assert world.read(paused) == [False]
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert token is not None
        done = client.post(pause, data={"csrf_token": token.group(1)})
        assert done.status_code == 303
    assert world.read(paused) == [True]
    assert world.read(
        select(PlatformAuditEvent.actor_admin_id).where(
            PlatformAuditEvent.action == "durable_timers.job.pause"
        )
    ) == [operator_id]
    with world.runtime.tenant_session(world.tenant) as db:
        listed = admin.list_jobs(db, tenant_id=world.tenant, catalogue=world.catalogue)
    assert [job.key for job in listed if job.module_code == "integration"] == []


@pytest.fixture
def clearing(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    """A database that also holds integration's tables, and its real module."""
    monkeypatch.setattr(
        isolation,
        "TIMER_VERSIONS",
        f"{isolation.TIMER_VERSIONS} {INTEGRATION_VERSIONS}",
    )
    databases = isolation.scratch.__wrapped__()
    urls = next(databases)
    manifests = [probe.timers_module, integration_module]
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_setting_domains(SettingDomainRegistry.from_manifests(manifests))
    made = World(urls, load="clearing_assembly")
    yield made
    made.close()
    next(databases, None)


def test_the_integrators_clearing_runs_every_minute_and_keeps_as_set(
    clearing: World,
) -> None:
    entry = clearing.catalogue.get("integration", "held_call_clearing")
    assert entry is not None and entry.spec.interval_seconds == 60
    with clearing.runtime.platform_session() as db:
        upsert_by_key(
            db,
            SettingDomain("integration"),
            "held_call.keep_hours",
            48,
            tenant_id=None,
        )
        _, binding, _ = edge.build(db, edge.registry_for(edge.IngressFake()))
        ages = {}
        for hours in (30, 50):
            call = HeldCall(
                installation_id=binding.installation_id,
                capability_binding_id=binding.id,
                sealed_value="sealed:v1:unreadable",
                received_at=clearing.now() - timedelta(hours=hours),
            )
            db.add(call)
            db.flush()
            ages[hours] = call.id
    clearing.fire("held_call_clearing")
    clearing.drive(clearing.ended("held_call_clearing"))
    assert [r.status for r in clearing.runs("held_call_clearing")] == ["succeeded"]
    # 30 hours old stays: the setting, not the default 24, decided.
    assert clearing.read(select(HeldCall.id)) == [ages[30]]
    assert clearing.read(
        select(PlatformAuditEvent.entity_id).where(
            PlatformAuditEvent.action == "integration.held_call.expired"
        )
    ) == [str(ages[50])]
    with clearing.runtime.platform_session() as db:
        job = admin.list_jobs(db, tenant_id=PLATFORM, catalogue=clearing.catalogue)
    found = next(j for j in job if j.job_code == "held_call_clearing")
    assert found.consecutive_failures == 0 and found.next_due_at is not None
    assert timedelta() < found.next_due_at - clearing.now() <= timedelta(seconds=60)


class _Elsewhere:
    """A platform relay of no particular module: it takes what it is handed."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def deliver(self, event, platform_db) -> None:
        self.seen.append(event.event_type)


def _another_event(world: World) -> None:
    with world.runtime.platform_session() as db:
        db.add(
            PlatformOutboxEvent(
                event_type="contract.activated", payload={}, status="pending"
            )
        )


def _wake_ups(world: World) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for event in world.read(select(PlatformOutboxEvent)):
        if event.event_type.startswith("durable_timers."):
            found.setdefault(event.event_type, []).append(event.status)
    return found


def test_a_platform_relay_running_beside_the_runner_takes_no_job_wake_up(
    world: World,
) -> None:
    relay, stop = _Elsewhere(), threading.Event()
    other = threading.Thread(
        target=platform_worker.run_forever,
        kwargs={
            "dispatcher_session_factory": world.platform_dispatcher.session_factory,
            "platform_session_factory": world.runtime.platform_session_factory,
            "transport": relay,
            "worker_id": "another-relay",
            "stop": stop,
            "poll_interval": 0.02,
        },
    )

    def relayed(count: int) -> None:
        """One more event of its own delivered: it has looked since."""
        _another_event(world)
        deadline = time.monotonic() + 20
        while len(relay.seen) < count:
            assert time.monotonic() < deadline, relay.seen
            time.sleep(0.02)

    other.start()
    try:
        relayed(1)
        # The job's own wake-up, and then the one of the run it queues.
        world.fire("beat")
        relayed(2)
        world.runner().drain_once()
        relayed(3)
        world.drive(world.ended("beat"))
        relayed(4)
    finally:
        stop.set()
        other.join(timeout=10)
    assert relay.seen == ["contract.activated"] * 4
    assert [r.status for r in world.runs("beat")] == ["succeeded"]
    assert len(world.effects("beat")) == 1


LOSSES = {
    "settled": "UPDATE public.platform_outbox_events SET status = 'sent' WHERE ",
    "dead": "UPDATE public.platform_outbox_events SET status = 'dead' WHERE ",
    "purged": "DELETE FROM public.platform_outbox_events WHERE ",
    "held": (
        "UPDATE public.platform_outbox_events SET status = 'claimed', "
        "leased_by = 'gone', leased_at = now() - interval '1 hour' WHERE "
    ),
}


def _lose(world: World, how: str, event_type: str) -> None:
    admin_engine = create_engine(world.urls["admin"])
    with admin_engine.begin() as conn:
        lost = conn.execute(
            text(LOSSES[how] + "event_type = :t AND status = 'pending'"),
            {"t": event_type},
        ).rowcount
    admin_engine.dispose()
    assert lost >= 1


def _bring_forward(world: World) -> None:
    """The interval passes."""
    admin_engine = create_engine(world.urls["admin"])
    with admin_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE public.platform_outbox_events SET available_at = now() "
                "WHERE status = 'pending'"
            )
        )
    admin_engine.dispose()


@pytest.mark.parametrize("how", sorted(LOSSES))
def test_the_regular_round_picks_up_a_job_whose_wake_up_was_lost(
    world: World, how: str
) -> None:
    world.runner().reconcile()
    _lose(world, how, JOB_DUE_EVENT)
    world.runner().reconcile()
    _bring_forward(world)
    world.drive(world.ended("beat", "flaky"))
    assert [r.status for r in world.runs("beat")] == ["succeeded"]


@pytest.mark.parametrize("how", sorted(LOSSES))
def test_the_regular_round_picks_up_a_queued_run_whose_wake_up_was_lost(
    world: World, how: str
) -> None:
    world.fire("beat")
    world.runner().drain_once()  # accepted: the run is queued
    assert [r.status for r in world.runs("beat")] == ["queued"]
    _lose(world, how, "durable_timers.task_due.jobs.v1")
    world.runner().reconcile()
    world.drive(world.ended("beat"), seconds=25)
    assert [r.status for r in world.runs("beat")] == ["succeeded"]
    assert len(world.effects("beat")) == 1


def _arrives_after_all(world: World, event_type: str) -> None:
    """The wake-up someone else took turns up again, beside its replacement."""
    admin_engine = create_engine(world.urls["admin"])
    with admin_engine.begin() as conn:
        back = conn.execute(
            text(
                "UPDATE public.platform_outbox_events SET status = 'pending', "
                "available_at = now() WHERE event_type = :t AND status = 'sent'"
            ),
            {"t": event_type},
        ).rowcount
    admin_engine.dispose()
    assert back >= 1


@pytest.mark.parametrize(
    "event_type", [JOB_DUE_EVENT, "durable_timers.task_due.jobs.v1"]
)
def test_a_taken_wake_up_arriving_after_the_rewrite_runs_nothing_twice(
    world: World, event_type: str
) -> None:
    if event_type == JOB_DUE_EVENT:
        world.runner().reconcile()
    else:
        world.fire("beat")
        world.runner().drain_once()
    _lose(world, "settled", event_type)
    world.runner().reconcile()
    _arrives_after_all(world, event_type)
    _bring_forward(world)
    world.drive(world.ended("beat"))
    for _ in range(5):
        world.runner().drain_once()
        world.supervisor.step(0.1)
    assert [r.status for r in world.runs("beat")] == ["succeeded"]
    assert len(world.effects("beat")) == 1


def test_a_job_process_holds_only_the_login_of_the_work_it_was_started_for(
    scratch: dict[str, str],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests(probe.mixed_assembly().modules)
    )
    install_audit_actions(
        AuditActionRegistry.from_manifests(probe.mixed_assembly().modules)
    )
    given: dict[int, str] = {}
    served: dict[int, set[bool]] = {}
    send = ChildProcess.send

    def watched(self, header, body=b""):
        if header["op"] == "load":
            given[self.pid] = json.dumps(header)
        elif header["op"] == "run":
            tenant = uuid.UUID(json.loads(body)["tenant_id"])
            served.setdefault(self.pid, set()).add(tenant == PLATFORM)
        return send(self, header, body)

    monkeypatch.setattr(ChildProcess, "send", watched)
    world = World(scratch, load="mixed_assembly")
    try:
        with world.runtime.tenant_session(world.tenant) as db:
            tasks.enqueue_task(
                db,
                tenant_id=world.tenant,
                task="tests_tasks:free",
                args={"device": "1"},
                lane="jobs",
            )
        world.fire("beat")

        def done() -> bool:
            with world.runtime.tenant_session(world.tenant) as db:
                theirs = db.scalars(select(TaskRun.status)).all()
            return theirs == ["succeeded"] and world.ended("beat")()

        world.drive(done)
    finally:
        world.close()
    platform_login = scratch["platform"].split("//")[1].split("@")[0]
    organisation_login = scratch["tenant"].split("//")[1].split("@")[0]
    assert sorted(map(sorted, served.values())) == [[False], [True]]
    for pid, kinds in served.items():
        other = organisation_login if True in kinds else platform_login
        assert f"//{other}@" not in given[pid], kinds


def test_a_dead_platform_event_is_recorded_before_it_is_marked_dead(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with world.runtime.platform_session() as db:
        db.add(
            PlatformOutboxEvent(
                event_type=JOB_DUE_EVENT, payload={"nothing": "known"}, status="pending"
            )
        )
    recorded = select(PlatformAuditEvent.action).where(
        PlatformAuditEvent.entity_type == "job"
    )

    def broken(self, event, db) -> None:
        raise RuntimeError("the audit cannot be written")

    with monkeypatch.context() as patched:
        patched.setattr(JobDispatchTransport, "dead_letter", broken)
        world.runner().drain_once()
    assert world.read(select(PlatformOutboxEvent.status)) != ["dead"]
    assert world.read(recorded) == []
    admin_engine = create_engine(world.urls["admin"])
    with admin_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE public.platform_outbox_events "
                "SET leased_at = now() - interval '1 hour' WHERE status = 'claimed'"
            )
        )
    admin_engine.dispose()
    world.runner().drain_once()
    assert world.read(select(PlatformOutboxEvent.status)) == ["dead"]
    assert world.read(recorded) == ["durable_timers.job.dead_letter"]
    assert [d.tenant_id for d in world.sink.dead] == [None]


def test_no_platform_login_setting_reaches_a_child_through_its_environment() -> None:
    kept = child_environment(
        {
            "PLATFORM_DATABASE_URL": "x",
            "PLATFORM_DATABASE_URL_FILE": "x",
            "RELAY_PLATFORM_DISPATCHER_DATABASE_URL_FILE": "x",
            "DATABASE_URL_FILE": "x",
        }
    )
    assert sorted(kept) == ["DATABASE_URL_FILE"]
