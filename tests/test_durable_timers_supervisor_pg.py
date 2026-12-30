"""The runner's parent and real child processes against real PostgreSQL."""

from __future__ import annotations

import dataclasses
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import dotmac_durable_timers.execution as execution_module
import dotmac_kernel.audit_actions as audit_actions_module
import dotmac_kernel.outbox_event_types as outbox_types_module
import dotmac_kernel.source_applications as source_applications_module
import pytest
from dotmac_durable_timers import admin, job_runs, tasks
from dotmac_durable_timers import probe as timers_probe
from dotmac_durable_timers.builtin import (
    purge_finished_runs,
    purge_published_outbox,
)
from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.execution import install_job_specs
from dotmac_durable_timers.health import LoggingHealthSink
from dotmac_durable_timers.jobs import (
    JobCatalogue,
    JobRunContext,
    arm,
)
from dotmac_durable_timers.limits import (
    DEFAULT_CHILD_MEMORY_BYTES,
    Lane,
    Retention,
    RunnerSettings,
    SettingsError,
)
from dotmac_durable_timers.models import JobState, TaskRun
from dotmac_durable_timers.probe import lane_warnings
from dotmac_durable_timers.rolecheck import dispatcher_readable_tables
from dotmac_durable_timers.run import (
    EXIT_REFUSED,
    RunnerConfigError,
    child_environment,
    parent_url,
    prepare,
    task_plan,
)
from dotmac_durable_timers.run import main as run_main
from dotmac_durable_timers.runner import JobRunner
from dotmac_durable_timers.supervisor import CHILD_TARGET, Supervisor
from dotmac_kernel import contributions
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.relay import RelayPolicy
from dotmac_kernel.messaging.worker import run_forever
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.source_applications import install_host_application
from sqlalchemy import create_engine, select, text

from tests import task_runner_probe as probe
from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    scratch,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE = "dotmac_starter_mt"
ASSEMBLY = "tests.task_runner_probe:assembly"

FAST = RunnerSettings(
    lanes={
        "default": Lane(slots=3, priority=5),
        "bulk": Lane(slots=2),
        "urgent": Lane(slots=2, priority=10),
        "jobs": Lane(slots=2),
    },
    total_slots=4,
    renew_seconds=0.5,
    abandon_seconds=4,
    lease_seconds=8,
    min_postpone_seconds=1,
    recover_seconds=0.5,
    reload_seconds=0.2,
    grace_seconds=2,
    stop_seconds=1,
    claim_stale_seconds=3,
)


@pytest.fixture(autouse=True)
def _vocabulary() -> Iterator[None]:
    previous = (
        audit_actions_module._active_registry,
        outbox_types_module._active_registry,
        source_applications_module._host_application,
        dict(execution_module._job_specs),
    )
    manifests = [probe.timers_module, probe.probe_module]
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_host_application(SOURCE)
    install_job_specs({("tests_tasks", spec.code): spec for spec in probe.JOBS})
    yield
    audit_actions_module._active_registry = previous[0]
    outbox_types_module._active_registry = previous[1]
    source_applications_module._host_application = previous[2]
    execution_module._job_specs.clear()
    execution_module._job_specs.update(previous[3])


class Sink:
    def __init__(self) -> None:
        self.dead: list = []

    def job_dead_lettered(self, dead_letter) -> None:
        self.dead.append(dead_letter)


class Faulty:
    """The tenant runtime, with a switch that cuts the parent off."""

    def __init__(self, inner: DatabaseRuntime) -> None:
        self.inner = inner
        self.cut = False

    def resolver_session(self):
        return self.inner.resolver_session()

    @contextmanager
    def tenant_session(self, tenant_id: object):
        if self.cut:
            raise ConnectionError("cut off")
        with self.inner.tenant_session(tenant_id) as db:
            yield db


class World:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls
        self.tenant_runtime = DatabaseRuntime.from_urls(
            database_url=parent_url(urls["tenant"])
        )
        self.dispatcher = DatabaseRuntime.from_urls(
            database_url=parent_url(urls["dispatcher"])
        )
        self.admin = create_engine(urls["admin"], isolation_level="AUTOCOMMIT")
        self.tenant = _make_tenant(urls["admin"])
        self.catalogue = JobCatalogue.from_registry(
            ModuleRegistry(probe.assembly().modules),
            module_planes=probe.assembly().module_planes,
        )
        self.settings = FAST
        self.sink = Sink()
        self.supervisors: list[Supervisor] = []

    def supervisor(self, **extra: object) -> Supervisor:
        values: dict[str, object] = {
            "tenant_runtime": self.tenant_runtime,
            "dispatcher_session_factory": self.dispatcher.session_factory,
            "child_env": child_environment(os.environ),
            "child_load": {
                "assembly": ASSEMBLY,
                "source_application": SOURCE,
                "database_url": self.urls["tenant"],
            },
            "settings_provider": lambda: self.settings,
            "declared_lanes": ("default", "bulk", "urgent", "jobs"),
            "health_sink": self.sink,
            "runner_name": f"test-{len(self.supervisors)}",
        }
        values.update(extra)
        made = Supervisor(**values)  # type: ignore[arg-type]
        self.supervisors.append(made)
        return made

    def drive(
        self, until: Callable[[], bool], *supervisors: Supervisor, seconds: float = 40
    ) -> None:
        """The time a child takes to start is not counted: it has a limit of its
        own (``child_start_seconds``) and depends on the machine."""
        deadline = time.monotonic() + seconds
        while not until():
            before = time.monotonic()
            assert before < deadline, self.states()
            for supervisor in supervisors:
                supervisor.step(0.05)
            if any(not s.ready for made in supervisors for s in made._slots):
                deadline += time.monotonic() - before

    def queue(self, task: str = "work", lane: str | None = None, **args) -> uuid.UUID:
        with self.tenant_runtime.tenant_session(self.tenant) as db:
            return tasks.enqueue_task(
                db,
                tenant_id=self.tenant,
                task=f"tests_tasks:{task}",
                args=args,
                lane=lane,
            )

    def run(self, run_id: uuid.UUID) -> TaskRun:
        with self.tenant_runtime.tenant_session(self.tenant) as db:
            run = db.get(TaskRun, run_id)
            assert run is not None
            db.expunge(run)
        return run

    def status(self, run_id: uuid.UUID) -> str:
        return self.run(run_id).status

    def states(self) -> list[tuple]:
        with self.tenant_runtime.tenant_session(self.tenant) as db:
            return [
                (r.task_code, r.status, r.attempt, r.crash_count, r.last_error_type)
                for r in db.scalars(select(TaskRun).order_by(TaskRun.queued_at))
            ]

    def effects(self) -> list[str]:
        with self.tenant_runtime.tenant_session(self.tenant) as db:
            return list(
                db.scalars(
                    select(AuditEvent.entity_id).where(
                        AuditEvent.entity_type == "effect"
                    )
                )
            )

    def sql(self, statement: str, **values: object) -> None:
        with self.admin.connect() as connection:
            connection.execute(text(statement), values)

    def close(self) -> None:
        for supervisor in self.supervisors:
            for slot in list(supervisor._slots):
                slot.child.kill()
        for runtime in (self.tenant_runtime, self.dispatcher):
            runtime.engine.dispose()
            runtime.platform_engine.dispose()
        self.admin.dispose()


@pytest.fixture
def world(scratch: dict[str, str]) -> Iterator[World]:  # noqa: F811
    made = World(scratch)
    yield made
    made.close()


def _children(supervisor: Supervisor) -> set[int]:
    return {slot.child.pid for slot in supervisor._slots}


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    if sys.platform == "linux":  # a slim image has no ps
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return True
        return stat.rpartition(")")[2].split()[0] == "Z"
    state = subprocess.run(  # noqa: S603
        ["/bin/ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
    ).stdout.strip()
    return state == "" or state.startswith("Z")


def _wait_gone(pid: int, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not _gone(pid):
        assert time.monotonic() < deadline, f"process {pid} is still alive"
        time.sleep(0.1)


def _running(world: World, *ids: uuid.UUID) -> Callable[[], bool]:
    return lambda: all(world.status(i) == "running" for i in ids)


def _with_children(world: World, count: int) -> Supervisor:
    """A supervisor whose children are up, so that a time limit that follows
    measures the queue and not how fast this machine starts an interpreter."""
    supervisor = world.supervisor()
    first = [
        world.queue("free", do="sleep", seconds=1, device=f"first-{n}")
        for n in range(count)
    ]
    world.drive(
        lambda: _ended(world, *first)() and supervisor.children >= count, supervisor
    )
    return supervisor


def _ended(world: World, *ids: uuid.UUID) -> Callable[[], bool]:
    return lambda: all(
        world.status(i) in {"succeeded", "failed", "cancelled", "refused"} for i in ids
    )


# ── ordinary work ───────────────────────────────────────────────────────────


def test_many_short_runs_use_few_children_and_happen_once(world: World) -> None:
    ids = [world.queue("free", device=str(n)) for n in range(30)]
    supervisor = world.supervisor()
    seen: set[int] = set()

    def done() -> bool:
        seen.update(_children(supervisor))
        return _ended(world, *ids)()

    world.drive(done, supervisor, seconds=90)
    assert {world.status(i) for i in ids} == {"succeeded"}
    assert sorted(world.effects()) == sorted(str(i) for i in ids)
    assert len(seen) <= FAST.total_slots


def test_two_runners_record_each_run_once(world: World) -> None:
    ids = [world.queue("free", device=str(n)) for n in range(40)]
    first, second = world.supervisor(), world.supervisor()
    world.drive(_ended(world, *ids), first, second, seconds=120)
    assert sorted(world.effects()) == sorted(str(i) for i in ids)
    assert {world.run(i).attempt for i in ids} == {1}


def test_no_dispatcher_setting_reaches_a_child(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RELAY_DISPATCHER_DATABASE_URL_FILE", "/nowhere")
    monkeypatch.setenv("DISPATCHER_PROBE", "x")
    run_id = world.queue(do="environment")
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor)
    assert world.run(run_id).result == {"names": []}


# ── failures ────────────────────────────────────────────────────────────────


def test_a_child_killed_mid_run_is_a_crash_with_no_effect(world: World) -> None:
    run_id = world.queue(do="die")
    supervisor = world.supervisor()
    world.drive(lambda: world.run(run_id).crash_count == 1, supervisor)
    run = world.run(run_id)
    assert (run.status, run.attempt) == ("waiting", 0)
    assert world.effects() == []


def test_a_child_gone_after_its_commit_leaves_the_run_succeeded(world: World) -> None:
    run_id = world.queue()
    supervisor = world.supervisor(
        child_target="tests.task_runner_probe:serve_and_die_after_commit"
    )
    world.drive(lambda: world.status(run_id) == "succeeded", supervisor)
    world.drive(lambda: supervisor.busy == 0, supervisor)
    run = world.run(run_id)
    assert (run.status, run.crash_count, run.attempt) == ("succeeded", 0, 1)
    assert world.effects() == [str(run_id)]


def test_a_child_that_cannot_start_claims_nothing_and_is_reported(
    world: World,
) -> None:
    run_id = world.queue()
    supervisor = world.supervisor(
        child_target="tests.task_runner_probe:serve_and_never_ready"
    )
    world.drive(lambda: supervisor.health.child_failures >= 2, supervisor)
    run = world.run(run_id)
    assert (run.status, run.attempt) == ("queued", 0)
    assert supervisor.report()["child_failures"] >= 2


def test_a_hanging_handler_is_killed_with_its_helper(world: World) -> None:
    run_id = world.queue("brief", do="helper")
    note = Path(f"/tmp/task-helper-{run_id}")  # noqa: S108
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor)
    helper = int(note.read_text())
    note.unlink()
    _wait_gone(helper)
    run = world.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", "TimeLimit")
    assert world.effects() == []


def test_a_handler_that_swallows_exceptions_still_stops(world: World) -> None:
    run_id = world.queue("brief", do="swallow", seconds=30)
    supervisor = world.supervisor()
    started = time.monotonic()
    world.drive(_ended(world, run_id), supervisor)
    assert time.monotonic() - started < 25
    assert world.run(run_id).last_error_type == "TimeLimit"
    assert world.effects() == []


@pytest.mark.parametrize("do", ["commit", "commit-and-swallow"])
def test_a_handler_that_commits_is_refused(world: World, do: str) -> None:
    run_id = world.queue(do=do)
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor)
    run = world.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", "HandlerCommitted")
    assert world.effects() == []


def test_a_cancel_stops_the_running_handler(world: World) -> None:
    run_id = world.queue(do="sleep")
    supervisor = world.supervisor()
    world.drive(_running(world, run_id), supervisor)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        tasks.cancel_run(db, tenant_id=world.tenant, run_id=run_id)
    world.drive(_ended(world, run_id), supervisor, seconds=20)
    assert world.status(run_id) == "cancelled"
    assert world.effects() == []


def test_a_memory_hungry_child_is_stopped_and_replaced(world: World) -> None:
    lanes = {**FAST.lanes, "default": Lane(slots=3, child_memory_bytes=400 * 2**20)}
    world.settings = dataclasses.replace(FAST, lanes=lanes)
    run_id = world.queue(do="memory")
    supervisor = world.supervisor()
    seen: set[int] = set()

    def crashed() -> bool:
        seen.update(_children(supervisor))
        return world.run(run_id).crash_count >= 1

    world.drive(crashed, supervisor)
    for pid in seen:
        _wait_gone(pid)


# ── being cut off, killed, and stopped ──────────────────────────────────────


def test_a_cut_off_runner_stops_its_children_before_the_lease_ends(
    world: World,
) -> None:
    run_id = world.queue(do="sleep")
    faulty = Faulty(world.tenant_runtime)
    supervisor = world.supervisor(tenant_runtime=faulty)
    world.drive(_running(world, run_id), supervisor)
    world.drive(lambda: supervisor.health.renewed is not None, supervisor)
    (pid,) = _children(supervisor)
    faulty.cut = True
    world.drive(lambda: supervisor.busy == 0, supervisor, seconds=20)
    _wait_gone(pid)
    # Stopped here while the row still says it is held.
    with world.admin.connect() as connection:
        held = connection.execute(
            text("SELECT lease_until > now() FROM mod_timers.task_runs WHERE id = :i"),
            {"i": str(run_id)},
        ).scalar_one()
    assert held is True


def test_a_killed_runner_takes_its_children_and_another_takes_over(
    world: World, tmp_path: Path
) -> None:
    run_id = world.queue(do="sleep", seconds=4)
    note = tmp_path / "children"
    script = tmp_path / "runner.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import os, sys, time
            from pathlib import Path
            sys.path[:0] = {sys.path!r}
            from tests.test_durable_timers_supervisor_pg import ASSEMBLY, SOURCE, FAST
            from tests import task_runner_probe as probe
            from dotmac_durable_timers.run import child_environment, parent_url
            from dotmac_durable_timers.supervisor import Supervisor
            from dotmac_kernel.outbox_event_types import (
                OutboxEventTypeRegistry, install_outbox_event_types)
            from dotmac_kernel.session_runtime import DatabaseRuntime
            install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(
                [probe.timers_module, probe.probe_module]))
            tenant = DatabaseRuntime.from_urls(
                database_url=parent_url({world.urls["tenant"]!r}))
            dispatcher = DatabaseRuntime.from_urls(
                database_url=parent_url({world.urls["dispatcher"]!r}))
            supervisor = Supervisor(
                tenant_runtime=tenant,
                dispatcher_session_factory=dispatcher.session_factory,
                child_env=child_environment(os.environ),
                child_load={{"assembly": ASSEMBLY, "source_application": SOURCE,
                            "database_url": {world.urls["tenant"]!r}}},
                settings_provider=lambda: FAST,
                declared_lanes=(), health_sink=None, runner_name="doomed")
            while True:
                supervisor.step(0.05)
                busy = [s.child.pid for s in supervisor._slots if s.run]
                if busy:
                    Path({str(note)!r}).write_text(str(busy[0]))
            """
        )
    )
    doomed = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script)], cwd=ROOT
    )
    try:
        deadline = time.monotonic() + 40
        while not (note.exists() and note.read_text()):
            assert doomed.poll() is None, "the doomed runner ended"
            assert time.monotonic() < deadline
            time.sleep(0.1)
        child = int(note.read_text())
    finally:
        doomed.send_signal(signal.SIGKILL)
        doomed.wait()
    _wait_gone(child)
    assert world.status(run_id) == "running"
    survivor = world.supervisor()
    world.drive(lambda: world.status(run_id) == "succeeded", survivor, seconds=90)
    run = world.run(run_id)
    assert (run.crash_count, run.attempt) == (1, 1)
    assert world.effects() == [str(run_id)]


def test_shutdown_lets_a_short_run_finish_and_hands_a_long_one_back(
    world: World,
) -> None:
    # Both children first, or the short run is over before the long one starts.
    first = _with_children(world, 2)
    short = world.queue("free", device="a", do="sleep", seconds=1)
    long = world.queue("free", device="b", do="sleep", seconds=60)
    later = None
    world.drive(_running(world, short, long), first)
    later = world.queue("free", device="c")
    pids = _children(first)
    first.shutdown()
    assert world.status(short) == "succeeded"
    assert world.status(later) == "queued"
    run = world.run(long)
    assert (run.status, run.attempt, run.crash_count) == ("waiting", 0, 0)
    assert first.children == 0
    for pid in pids:
        _wait_gone(pid)
    second = world.supervisor()
    world.drive(_running(world, long), second, seconds=20)


# ── lanes and limits ────────────────────────────────────────────────────────


def test_the_total_stops_new_work_while_lanes_have_room(world: World) -> None:
    world.settings = dataclasses.replace(FAST, total_slots=2)
    ids = [world.queue("free", device=str(n), do="sleep") for n in range(4)]
    supervisor = world.supervisor()
    world.drive(lambda: supervisor.busy == 2, supervisor)
    for _ in range(40):
        supervisor.step(0.05)
    assert supervisor.busy == 2
    assert sorted(world.status(i) for i in ids) == ["queued"] * 2 + ["running"] * 2
    world.settings = dataclasses.replace(FAST, total_slots=3)
    world.drive(lambda: supervisor.busy == 3, supervisor)


def test_a_reserved_lane_starts_while_the_others_are_full(world: World) -> None:
    lanes = {**FAST.lanes, "urgent": Lane(slots=2, reserved=1, priority=10)}
    world.settings = dataclasses.replace(FAST, lanes=lanes, total_slots=3)
    bulk = [world.queue("free", device=str(n), do="sleep") for n in range(4)]
    supervisor = world.supervisor()
    world.drive(lambda: supervisor.busy == 2, supervisor)
    for _ in range(40):
        supervisor.step(0.05)
    assert supervisor.busy == 2
    urgent = world.queue("urgent", device="z", do="sleep")
    world.drive(_running(world, urgent), supervisor, seconds=20)
    assert supervisor.busy == 3
    assert sum(world.status(i) == "running" for i in bulk) == 2


def test_a_long_run_does_not_delay_another_lane(world: World) -> None:
    long = world.queue("bulk", device="a", do="sleep")
    supervisor = world.supervisor()
    world.drive(_running(world, long), supervisor)
    short = world.queue("urgent", device="b")
    world.drive(_ended(world, short), supervisor, seconds=20)
    assert world.status(long) == "running"


def test_on_a_shared_key_the_higher_lane_goes_first(world: World) -> None:
    holder = world.queue("work", device="k", do="sleep", seconds=3)
    supervisor = world.supervisor()
    world.drive(_running(world, holder), supervisor)
    bulk = world.queue("bulk", device="k")
    time.sleep(0.2)
    urgent = world.queue("urgent", device="k")
    world.drive(_ended(world, holder, bulk, urgent), supervisor, seconds=90)
    assert world.run(urgent).started_at < world.run(bulk).started_at


def test_settings_that_contradict_each_other_are_refused(world: World) -> None:
    with pytest.raises(SettingsError, match="reserve 3 places .* total is 2"):
        RunnerSettings(
            lanes={"a": Lane(slots=2, reserved=2), "b": Lane(slots=1, reserved=1)},
            total_slots=2,
        )
    with pytest.raises(SettingsError, match="may only run 1"):
        RunnerSettings(lanes={"a": Lane(slots=1, reserved=2)})
    supervisor = world.supervisor()

    def broken() -> RunnerSettings:
        return RunnerSettings(total_slots=0)

    supervisor._provider = broken
    time.sleep(0.3)
    supervisor.step()
    assert supervisor.settings.total_slots == FAST.total_slots
    assert "total_slots" in str(supervisor.health.settings_refused)
    with pytest.raises(SettingsError):
        world.supervisor(settings_provider=broken)


def test_start_up_refuses_bad_settings(world: World) -> None:
    spec = probe.assembly()
    provider, lanes = task_plan(spec, world.catalogue)
    assert {"default", "bulk", "urgent", "jobs"} <= lanes
    bad = dataclasses.replace(
        spec,
        providers={"durable_timers.lanes": lambda: RunnerSettings(total_slots=0)},
    )
    with pytest.raises(RunnerConfigError, match="total_slots"):
        task_plan(bad, world.catalogue)


@pytest.mark.parametrize("task", ["free", "talk"])
@pytest.mark.parametrize(
    ("assembly", "seen"), [("assembly", 0), ("assembly_with_own_setting", 2)]
)
def test_a_handler_sees_rows_guarded_by_the_applications_own_setting(
    world: World, task: str, assembly: str, seen: int
) -> None:
    other = uuid.uuid4()
    world.sql("CREATE TABLE public.probe_rows (organization_id uuid NOT NULL)")
    for owner in (world.tenant, world.tenant, other):
        world.sql("INSERT INTO public.probe_rows VALUES (:o)", o=owner)
    world.sql("ALTER TABLE public.probe_rows ENABLE ROW LEVEL SECURITY")
    world.sql(
        "CREATE POLICY own ON public.probe_rows USING (organization_id = "
        f"NULLIF(current_setting('{probe.OWN_SETTING}', true), '')::uuid)"
    )
    world.sql("GRANT SELECT ON public.probe_rows TO app_user")
    run = world.queue(task, do="rows")
    supervisor = world.supervisor(
        child_load={
            "assembly": f"tests.task_runner_probe:{assembly}",
            "source_application": SOURCE,
            "database_url": world.urls["tenant"],
        }
    )
    world.drive(_ended(world, run), supervisor)
    assert world.status(run) == "succeeded"
    counted = [e for e in world.effects() if e.startswith("rows:")]
    assert counted == [f"rows:{run}:{seen}"] * (2 if task == "talk" else 1)


def _preparing(world: World, monkeypatch: pytest.MonkeyPatch, how: str) -> Supervisor:
    monkeypatch.setenv("PROBE_PREPARE", how)
    return world.supervisor(
        child_env=child_environment(os.environ),
        child_load={
            "assembly": "tests.task_runner_probe:assembly_that_prepares",
            "source_application": SOURCE,
            "database_url": world.urls["tenant"],
        },
    )


def test_every_handler_gets_a_session_the_application_made_ready(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task, a task with its own sessions and a job; none does it itself."""
    from datetime import UTC, datetime

    supervisor = _preparing(world, monkeypatch, "marks")
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    runs = [world.queue("free", do="own"), world.queue("talk", do="own")]
    _arm_now(world, "ok")

    def done() -> bool:
        runner.drain_once()
        return _ended(world, *runs)() and [
            r.status for r in _job_runs(world, "ok")
        ] == ["succeeded"]

    world.drive(done, supervisor)
    assert {world.status(run) for run in runs} == {"succeeded"}
    own = [e for e in world.effects() if e.startswith("own:")]
    assert own == [f"own:{world.tenant}"] * 4  # free, talk twice, the job


@pytest.mark.parametrize("task", ["free", "talk"])
@pytest.mark.parametrize(
    ("how", "error"), [("fails", "LookupError"), ("other", "WrongOrganisation")]
)
def test_a_session_that_cannot_be_made_ready_fails_the_run(
    world: World, monkeypatch: pytest.MonkeyPatch, task: str, how: str, error: str
) -> None:
    supervisor = _preparing(world, monkeypatch, how)
    run = world.queue(task, do="own")
    world.drive(_ended(world, run), supervisor)
    ended = world.run(run)
    assert (ended.status, ended.last_error_type) == ("failed", error)
    assert world.effects() == []


def test_a_short_fault_while_a_session_is_opened_is_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PROBE_PREPARE_FLAG", str(tmp_path / "blip"))
    supervisor = _preparing(world, monkeypatch, "blip")
    run = world.queue("retried")
    world.drive(_ended(world, run), supervisor)
    ended = world.run(run)
    assert (ended.status, ended.attempt) == ("succeeded", 2)


def test_the_runner_itself_sets_the_applications_own_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("_active", "_datasets"):  # put back what start-up installs
        monkeypatch.setattr(contributions, name, getattr(contributions, name))
    files = []
    for which in ("dispatcher", "database"):
        dsn = tmp_path / which
        dsn.write_text(f"postgresql+psycopg://{which}@127.0.0.1:1/none")
        dsn.chmod(0o400)
        files.append(f"--{which}-dsn-file={dsn}")
    made: list[dict[str, object]] = []

    def from_urls(**values: object) -> DatabaseRuntime:
        made.append(values)
        raise RuntimeError("far enough")

    monkeypatch.setattr(DatabaseRuntime, "from_urls", from_urls)
    target = "tests.task_runner_probe:assembly_with_own_setting"
    code = run_main([f"--assembly={target}", f"--source-application={SOURCE}", *files])
    assert code == EXIT_REFUSED
    (tenant,) = made
    assert tenant["legacy_tenant_settings"] == (probe.OWN_SETTING,)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("legacy_tenant_settings", "app.other_name"),
        ("legacy_tenant_settings", ["app.other_name"]),
        ("legacy_tenant_settings", (1,)),
        ("prepare_session", "tests.somewhere:prepare"),
    ],
)
def test_start_up_refuses_session_settings_it_cannot_use(
    key: str, value: object
) -> None:
    providers = {
        "durable_timers.health_sink": LoggingHealthSink(),
        f"durable_timers.{key}": value,
    }
    spec = dataclasses.replace(probe.assembly(), providers=providers)
    with pytest.raises(RunnerConfigError, match=key):
        prepare(spec, source_application=SOURCE)


def test_work_nobody_serves_is_reported(world: World, tmp_path: Path) -> None:
    lanes = {**FAST.lanes, "bulk": Lane(slots=0)}
    world.settings = dataclasses.replace(FAST, lanes=lanes)
    world.queue("bulk", device="a")
    supervisor = world.supervisor()
    world.drive(
        lambda: "bulk" in supervisor.health.lanes
        and supervisor.health.lanes["bulk"].waiting == 1,
        supervisor,
    )
    from dotmac_durable_timers.heartbeat import Heartbeat

    beat = Heartbeat(
        tmp_path / "beat",
        worker_id="w",
        clock=datetime.now,
    )
    beat.report(supervisor.report())
    beat.tick()
    (warning,) = lane_warnings(str(tmp_path / "beat"))
    assert "lane bulk" in warning and "not served" in warning


def test_the_dispatcher_cannot_read_runs_or_schedules(world: World) -> None:
    assert dispatcher_readable_tables(world.dispatcher.session_factory) == []
    world.sql("GRANT USAGE ON SCHEMA mod_timers TO outbox_dispatcher")
    world.sql("GRANT SELECT ON mod_timers.task_runs TO outbox_dispatcher")
    assert dispatcher_readable_tables(world.dispatcher.session_factory) == [
        "mod_timers.task_runs"
    ]


# ── steps: one part queues the next ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("parts", "statuses"),
    [
        ("a,b,c", ["succeeded", "succeeded", "succeeded"]),
        # The failing part takes the queueing of the next one back with it.
        ("a,bad,c", ["succeeded", "failed"]),
    ],
)
def test_a_chain_is_each_part_queueing_the_next(
    world: World, parts: str, statuses: list[str]
) -> None:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        tasks.enqueue_task(
            db,
            tenant_id=world.tenant,
            task="tests_tasks:free",
            args={"do": f"step:{parts}"},
        )
    supervisor = world.supervisor()

    def seen() -> list[str]:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            runs = tasks.list_runs(db, tenant_id=world.tenant)
        return sorted((view.status for view in runs), reverse=True)

    world.drive(lambda: seen() == sorted(statuses, reverse=True), supervisor)


# ── scheduled jobs take the same route ──────────────────────────────────────


def _runner(
    world: World, supervisor: Supervisor, now, organisations=None, **extra: object
) -> JobRunner:
    return JobRunner(
        **extra,  # type: ignore[arg-type]
        catalogue=world.catalogue,
        transport=JobDispatchTransport(
            catalogue=world.catalogue,
            health=world.sink,
            clock=now,
            organisations=organisations,
        ),
        organisations=organisations,
        dispatcher_session_factory=world.dispatcher.session_factory,
        tenant_runtime=world.tenant_runtime,
        worker_id="jobs",
        clock=now,
        policy=RelayPolicy(batch_size=10),
        supervisor=supervisor,
    )


def _state(world: World, code: str) -> JobState | None:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        state = db.scalar(select(JobState).where(JobState.job_code == code))
        if state is not None:
            db.expunge(state)
    return state


def _arm_now(world: World, code: str) -> None:
    from datetime import UTC, datetime, timedelta

    entry = world.catalogue.get("tests_tasks", code)
    assert entry is not None
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        arm(
            db,
            tenant_id=world.tenant,
            entry=entry,
            now=datetime.now(UTC),
            # Due already by the database's clock too: the claim compares this
            # app-side stamp with the database's now().
            due_at=datetime.now(UTC) - timedelta(seconds=5),
        )


@pytest.mark.parametrize(
    ("limit", "purge"),
    # The setting, or half the soft limit (80% of the lane's hard limit).
    [(None, 100.0), (20, 8.0)],
)
def test_a_job_gets_the_retention_of_the_runners_settings(
    world: World, monkeypatch: pytest.MonkeyPatch, limit: int | None, purge: float
) -> None:
    from datetime import UTC, datetime

    monkeypatch.setenv("PROBE_RETENTION", "1")
    lanes = {**FAST.lanes, "jobs": Lane(hard_limit_seconds=limit)}
    kept = Retention(ended_runs_seconds=5, purge_seconds=100.0)
    world.settings = dataclasses.replace(FAST, lanes=lanes, retention=kept)
    supervisor = world.supervisor(child_env=child_environment(os.environ))
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    _arm_now(world, "ok")

    def done() -> bool:
        runner.drain_once()
        return [r.status for r in _job_runs(world, "ok")] == ["succeeded"]

    world.drive(done, supervisor)
    state = _state(world, "ok")
    assert state is not None
    assert state.last_detail == f"5 {purge}"


def test_a_fault_in_the_platform_claim_leaves_organisation_work_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    platform = DatabaseRuntime.from_urls(
        database_url=parent_url(world.urls["platform_dispatcher"])
    )
    claim = "public.claim_platform_outbox_batch_by_type(text, integer, integer, text[])"
    world.sql(f"REVOKE EXECUTE ON FUNCTION {claim} FROM platform_outbox_dispatcher")
    supervisor = world.supervisor(
        platform_dispatcher_session_factory=platform.session_factory,
        platform_child_load={},
    )
    runner = _runner(
        world,
        supervisor,
        lambda: datetime.now(UTC),
        platform_dispatcher_session_factory=platform.session_factory,
    )
    # A lane below the others, so that faults are met before it is reached.
    waiting = world.queue("free", lane="bulk", device="1")
    _arm_now(world, "ok")

    def done() -> bool:
        runner.drain_once()
        return _ended(world, waiting)() and [
            r.status for r in _job_runs(world, "ok")
        ] == ["succeeded"]

    world.drive(done, supervisor, seconds=30)
    assert supervisor.report()["platform_fault"]
    monkeypatch.setattr(
        timers_probe,
        "read_heartbeat",
        lambda _path: SimpleNamespace(tasks=supervisor.report()),
    )
    assert any("platform" in line for line in timers_probe.lane_warnings("unused"))

    world.sql(f"GRANT EXECUTE ON FUNCTION {claim} TO platform_outbox_dispatcher")

    def healed() -> bool:
        runner.drain_once()
        return not supervisor.report()["platform_fault"]

    # Work in every lane, so that the platform is asked again.
    for lane in ("default", "bulk", "urgent", "jobs"):
        world.queue("free", lane=lane, device=lane)
    world.drive(healed, supervisor, seconds=30)
    platform.engine.dispose()


def test_a_relay_claiming_everything_leaves_the_wake_ups_to_the_runner(
    world: World,
) -> None:
    from datetime import UTC, datetime

    seen: list[str] = []

    class Elsewhere:
        def deliver(self, event, tenant_db) -> None:
            seen.append(event.event_type)

    stop = threading.Event()
    relay = threading.Thread(
        target=run_forever,
        kwargs={
            "dispatcher_session_factory": world.dispatcher.session_factory,
            "tenant_session_factory": world.tenant_runtime.session_factory,
            "transport": Elsewhere(),
            "worker_id": "another-relay",
            "stop": stop,
            "poll_interval": 0.02,
        },
    )

    def relayed(count: int) -> None:
        """One more event of its own delivered: it has looked since."""
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            db.add(
                OutboxEvent(
                    tenant_id=world.tenant,
                    event_type="contract.activated",
                    payload={},
                    status="pending",
                )
            )
        deadline = time.monotonic() + 20
        while len(seen) < count:
            assert time.monotonic() < deadline, seen
            time.sleep(0.02)

    supervisor = world.supervisor()
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    relay.start()
    try:
        relayed(1)
        _arm_now(world, "ok")
        queued = world.queue("free", device="1")
        relayed(2)
        runner.drain_once()
        relayed(3)

        def done() -> bool:
            runner.drain_once()
            return _ended(world, queued)() and [
                r.status for r in _job_runs(world, "ok")
            ] == ["succeeded"]

        world.drive(done, supervisor, seconds=30)
        # Not a lost process whose run was recovered.
        assert [r.crash_count for r in _job_runs(world, "ok")] == [0]
        assert world.run(queued).crash_count == 0
        relayed(4)
    finally:
        stop.set()
        relay.join(timeout=10)
    assert seen == ["contract.activated"] * 4


def _job_runs(world: World, code: str) -> list[TaskRun]:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        runs = list(
            db.scalars(
                select(TaskRun)
                .where(TaskRun.kind == "job", TaskRun.task_code == code)
                .order_by(TaskRun.queued_at)
            )
        )
        db.expunge_all()
    return runs


def test_a_due_job_runs_in_a_child_and_a_failing_one_is_dead_lettered(
    world: World,
) -> None:
    from datetime import UTC, datetime

    supervisor = world.supervisor()
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    _arm_now(world, "ok")
    _arm_now(world, "fails")
    deadline = time.monotonic() + 60
    while not (
        world.sink.dead
        and _state(world, "ok") is not None
        and _state(world, "ok").last_outcome == "ok"  # type: ignore[union-attr]
    ):
        assert time.monotonic() < deadline, world.states()
        runner.drain_once()
        supervisor.step(0.05)
    (run,) = _job_runs(world, "ok")
    assert run.status == "succeeded" and run.lane == "jobs"
    assert world.effects() == [f"{world.tenant}:tests_tasks:ok:1"]
    failed = _state(world, "fails")
    assert failed is not None and failed.last_outcome == "dead_letter"
    assert failed.consecutive_failures == 2 and failed.last_detail == "RuntimeError"
    (dead,) = world.sink.dead
    assert (dead.job_code, dead.attempts, dead.error) == ("fails", 2, "RuntimeError")
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        audits = db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "durable_timers.job.dead_letter"
            )
        ).all()
        assert [a.entity_id for a in audits] == ["tests_tasks:fails"]


def test_a_job_longer_than_its_interval_is_not_queued_twice(world: World) -> None:
    from datetime import UTC, datetime

    supervisor = world.supervisor()
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    _arm_now(world, "ok")
    assert runner.drain_once() == 1  # queued, and nothing runs it
    _arm_now(world, "ok")
    assert runner.drain_once() == 1
    assert len(_job_runs(world, "ok")) == 1


def test_a_job_paused_after_it_was_queued_does_not_run(world: World) -> None:
    from datetime import UTC, datetime

    supervisor = world.supervisor()
    runner = _runner(world, supervisor, lambda: datetime.now(UTC))
    _arm_now(world, "ok")
    assert runner.drain_once() == 1
    entry = world.catalogue.get("tests_tasks", "ok")
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.pause(
            db,
            tenant_id=world.tenant,
            entry=entry,  # type: ignore[arg-type]
            now=datetime.now(UTC),
            actor="t",
        )
    (run,) = _job_runs(world, "ok")
    world.drive(_ended(world, run.id), supervisor)
    assert world.effects() == []
    assert _state(world, "ok").last_outcome == "skipped_paused"  # type: ignore[union-attr]


# ── purges ──────────────────────────────────────────────────────────────────


def test_both_purges_take_only_what_is_long_ended(world: World) -> None:
    from datetime import UTC, datetime, timedelta

    old = world.queue("free", device="old")
    supervisor = world.supervisor()
    world.drive(_ended(world, old), supervisor)
    young = world.queue("free", device="young")
    world.drive(_ended(world, young), supervisor)
    waiting = world.queue("free", device="waiting", do="sleep")
    world.sql(
        "UPDATE mod_timers.task_runs SET finished_at = now() - interval '15 days' "
        "WHERE id = :i",
        i=str(old),
    )
    world.sql(
        "UPDATE outbox_events SET sent_at = now() - interval '8 days' "
        "WHERE payload->>'run_id' = :i",
        i=str(old),
    )
    context = JobRunContext(
        tenant_id=world.tenant,
        module_code="durable_timers",
        job_code="purge",
        generation=1,
        timer_id=uuid.UUID(int=0),
        idempotency_key="k",
        attempt=1,
        scheduled_for=datetime.now(UTC),
        started_at=datetime.now(UTC) + timedelta(seconds=1),
    )
    scope = TenantScope(world.tenant)
    longer = Retention(ended_runs_seconds=16 * 86_400, sent_events_seconds=9 * 86_400)
    kept = dataclasses.replace(context, retention=longer)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        assert purge_finished_runs(db, scope, kept).counters["deleted"] == 0
        assert purge_published_outbox(db, scope, kept).counters["deleted"] == 0
        assert purge_finished_runs(db, scope, context).counters["deleted"] == 1
        assert purge_published_outbox(db, scope, context).counters["deleted"] == 1
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        assert set(db.scalars(select(TaskRun.id))) == {young, waiting}
        assert len(db.scalars(select(OutboxEvent.id)).all()) == 2


def test_the_child_target_is_the_worker() -> None:
    assert CHILD_TARGET == "dotmac_durable_timers.worker:serve"


def test_a_run_that_just_finished_is_not_taken_for_lost(world: World) -> None:
    run_id = world.queue(do="sleep")
    supervisor = world.supervisor()
    world.drive(_running(world, run_id), supervisor)
    (child,) = (s.child for s in supervisor._slots if s.run is not None)
    # As after the child's commit, before its answer is read.
    world.sql(
        "UPDATE mod_timers.task_runs SET status = 'succeeded', run_token = NULL, "
        "lease_until = NULL, finished_at = now() WHERE id = :i",
        i=str(run_id),
    )
    until = time.monotonic() + 3 * world.settings.renew_seconds
    while time.monotonic() < until:
        supervisor.step(0.05)
    assert [s.child for s in supervisor._slots if s.run is not None] == [child]


def test_a_swallowed_database_fault_is_still_tried_again(world: World) -> None:
    run_id = world.queue("free", do="cut")
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor, seconds=90)
    run = world.run(run_id)
    assert (run.status, run.attempt) == ("succeeded", 2), world.states()
    assert world.effects() == [str(run_id)]


@pytest.mark.parametrize("task", ["free", "talk"])
@pytest.mark.parametrize(
    ("do", "ended"),
    [
        # SQLAlchemy rolls back by itself when a write fails: not the handler.
        ("write-cut", ("succeeded", 2, None)),
        ("write-cut-swallowed", ("succeeded", 2, None)),
        ("write-duplicate", ("succeeded", 1, None)),
        # The handler's own is still noticed, also after such a fault.
        ("write-cut-rollback", ("failed", 1, "HandlerCommitted")),
    ],
)
def test_a_failed_write_is_told_from_the_handlers_own_rollback(
    world: World, task: str, do: str, ended: tuple[str, int, str | None]
) -> None:
    run_id = world.queue(task, do=do)
    # The usual wait before a second attempt is half a minute.
    world.drive(_ended(world, run_id), world.supervisor(), seconds=90)
    run = world.run(run_id)
    error = run.last_error_type if ended[0] == "failed" else None
    assert (run.status, run.attempt, error) == ended, world.states()
    assert run.crash_count == 0
    if task == "free":
        assert world.effects() == ([str(run_id)] if ended[0] == "succeeded" else [])


@pytest.mark.parametrize("task", ["free", "talk"])
def test_a_handler_that_closes_its_session_has_not_succeeded(
    world: World, task: str
) -> None:
    run_id = world.queue(task, do="close")
    world.drive(_ended(world, run_id), world.supervisor())
    run = world.run(run_id)
    assert (run.status, run.last_error_type, run.attempt) == (
        "failed",
        "HandlerCommitted",
        1,
    )
    # What it had written before is gone, which is why it may not count as done.
    assert str(run_id) not in world.effects()
    assert f"lost:{run_id}" not in world.effects()


def test_a_declared_failure_is_tried_again_in_a_child(world: World) -> None:
    run_id = world.queue("retried", do="flaky")
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor, seconds=60)
    run = world.run(run_id)
    assert (run.status, run.attempt) == ("succeeded", 2), world.states()
    assert world.effects() == [str(run_id)]


# ── the third review: J1 to J8 ──────────────────────────────────────────────


def _queue_for(world: World, tenant: uuid.UUID, task: str, **args) -> uuid.UUID:
    with world.tenant_runtime.tenant_session(tenant) as db:
        return tasks.enqueue_task(
            db,
            tenant_id=tenant,
            task=f"tests_tasks:{task}",
            args=args,
        )


def _status_for(world: World, tenant: uuid.UUID, run_id: uuid.UUID) -> str:
    with world.tenant_runtime.tenant_session(tenant) as db:
        run = db.get(TaskRun, run_id)
        assert run is not None
        return run.status


def test_the_time_limit_holds_while_the_parent_is_stuck(world: World) -> None:
    world.settings = dataclasses.replace(
        world.settings, abandon_seconds=7, lease_seconds=10
    )
    stuck: dict[str, object] = {}

    def settings() -> RunnerSettings:
        pid = stuck.pop("pid", None)
        if pid is not None:
            time.sleep(9)
            stuck["gone"] = _gone(int(pid))
        return world.settings

    run_id = world.queue("brief", do="sleep")
    supervisor = world.supervisor(settings_provider=settings)
    world.drive(_running(world, run_id), supervisor)
    (stuck["pid"],) = _children(supervisor)
    world.drive(lambda: "gone" in stuck, supervisor)
    assert stuck["gone"], "the child outlived its limit while the parent was stuck"
    world.drive(_ended(world, run_id), supervisor)
    assert world.run(run_id).last_error_type == "TimeLimit", world.states()


def test_one_failing_audit_does_not_block_recovery(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        job = tasks.queue_job_run(
            db,
            tenant_id=world.tenant,
            module_code="tests_tasks",
            job_code="fails",
            lane="jobs",
            args={
                "generation": 1,
                "timer_id": str(uuid.UUID(int=0)),
                "scheduled_for": "2026-12-22T00:00:00+00:00",
            },
        )
    assert job is not None
    once, free = world.queue("once"), world.queue("free")
    world.sql(
        "UPDATE mod_timers.task_runs SET status = 'running', "
        "run_token = gen_random_uuid(), lease_until = now() - interval '1 second', "
        "wake_event_id = NULL, attempt = 1, crash_count = 2"
    )

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit down")

    supervisor = world.supervisor()
    with monkeypatch.context() as patch:
        patch.setattr(job_runs, "audit_dead_letter", broken)
        supervisor._recover()
    states = [world.status(i) for i in (job, once, free)]
    assert states == ["failed"] * 3, world.states()
    assert _state(world, "fails") is None or not _state(world, "fails").dead_lettered_at
    supervisor._next_recover = 0.0
    supervisor._recover()
    assert _state(world, "fails").dead_letter_event_id == job  # type: ignore[union-attr]
    assert len(world.sink.dead) == 1


def test_a_busy_key_does_not_hold_up_another_organisation(world: World) -> None:
    other = _make_tenant(world.urls["admin"])
    supervisor = _with_children(world, 2)
    holder = world.queue("work", do="sleep", device="x", seconds=60)
    world.drive(_running(world, holder), supervisor)
    # In one transaction: one by one takes longer than the holder's lease.
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        for _ in range(300):
            tasks.enqueue_task(
                db,
                tenant_id=world.tenant,
                task="tests_tasks:work",
                args={"device": "x"},
            )
            supervisor.keep_alive()
    run_id = _queue_for(world, other, "free")
    world.drive(
        lambda: _status_for(world, other, run_id) == "succeeded",
        supervisor,
        seconds=10,
    )
    # The key was busy all along, or this has shown nothing.
    assert world.run(holder).attempt == 1 and world.status(holder) == "running"


def test_organisations_take_turns(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, total_slots=1)
    first = [world.queue("free", do="sleep", seconds=0.2) for _ in range(30)]
    other = _make_tenant(world.urls["admin"])
    run_id = _queue_for(world, other, "free")
    supervisor = world.supervisor()
    world.drive(
        lambda: _status_for(world, other, run_id) == "succeeded",
        supervisor,
        seconds=60,
    )
    done = sum(world.status(i) == "succeeded" for i in first)
    assert done <= 5, f"{done} runs of the first organisation went first"


def test_a_stale_memory_reading_does_not_kill_a_new_run(world: World) -> None:
    lane = dataclasses.replace(
        world.settings.lanes["default"], child_memory_bytes=1024**3
    )
    world.settings = dataclasses.replace(
        world.settings, lanes={**world.settings.lanes, "default": lane}
    )
    supervisor = world.supervisor()
    first = world.queue("free")
    world.drive(_ended(world, first), supervisor)
    supervisor._next_memory = float("inf")
    for slot in supervisor._slots:
        slot.memory = 1 << 40
    run_id = world.queue("once")
    world.drive(_ended(world, run_id), supervisor)
    assert world.status(run_id) == "succeeded", world.states()


def test_idle_children_never_block_new_work(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, total_memory_bytes=1)
    supervisor = world.supervisor()
    first = world.queue("free")
    world.drive(_ended(world, first), supervisor)
    time.sleep(1.1)  # its memory is read
    supervisor.step(0.05)
    second = world.queue("free")
    world.drive(_ended(world, second), supervisor, seconds=20)
    assert [world.run(i).crash_count for i in (first, second)] == [0, 0]


def test_a_lane_has_a_memory_limit_unless_it_says_otherwise() -> None:
    assert Lane().child_memory_bytes == DEFAULT_CHILD_MEMORY_BYTES
    assert Lane(child_memory_bytes=None).child_memory_bytes is None


# ── a run that cannot start, and the order of the others ────────────────────


def _rename(world: World, run_id: uuid.UUID, code: str) -> None:
    """As a runner of another version would see it: a task it does not know."""
    world.sql(
        "UPDATE mod_timers.task_runs SET task_code = :c WHERE id = :i",
        c=code,
        i=run_id,
    )


def test_a_refused_run_does_not_hold_up_its_key(world: World) -> None:
    holder = world.queue(do="sleep", seconds=4)
    supervisor = world.supervisor()
    world.drive(_running(world, holder), supervisor)
    bad = world.queue()
    _rename(world, bad, "gone")
    good = [world.queue() for _ in range(5)]
    world.drive(_ended(world, holder, *good), supervisor, seconds=45)
    assert {world.status(i) for i in good} == {"succeeded"}
    assert world.status(bad) == "queued"


def test_a_refused_run_ends_as_refused_and_can_be_repeated(world: World) -> None:
    world.settings = dataclasses.replace(FAST, refused_after_seconds=1)
    bad = world.queue()
    _rename(world, bad, "gone")
    supervisor = world.supervisor()
    world.sql(
        "UPDATE mod_timers.task_runs SET refused_since = now() - interval '1 hour' "
        "WHERE id = :i",
        i=bad,
    )
    world.drive(lambda: world.status(bad) == "refused", supervisor)
    assert world.run(bad).last_error_type == "UnknownTask"

    def repeat() -> uuid.UUID | None:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            return tasks.repeat_run(db, tenant_id=world.tenant, run_id=bad)

    with pytest.raises(tasks.TaskError):
        repeat()
    _rename(world, bad, "work")
    again = repeat()
    assert again is not None
    assert repeat() is None
    world.drive(_ended(world, again), supervisor)
    assert world.status(again) == "succeeded"


def test_a_strict_key_waits_behind_a_refused_run(world: World) -> None:
    supervisor = _with_children(world, 1)
    bad = world.queue("strict")
    _rename(world, bad, "gone")
    later = world.queue("strict")
    end = time.monotonic() + 6
    while time.monotonic() < end:
        supervisor.step(0.05)
    assert (world.status(bad), world.status(later)) == ("queued", "queued")
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        view = tasks.get_run(db, tenant_id=world.tenant, run_id=bad)
        assert view is not None and view.note == tasks.HOLDS_KEY_NOTE
        tasks.cancel_run(db, tenant_id=world.tenant, run_id=bad)
    world.drive(_ended(world, later), supervisor, seconds=90)
    assert world.status(later) == "succeeded"


def test_a_strict_key_waits_behind_a_retry(world: World) -> None:
    first = world.queue("strict", do="flaky")
    second = world.queue("strict")
    world.drive(_ended(world, first, second), world.supervisor(), seconds=60)
    assert world.effects() == [str(first), str(second)]


def test_the_oldest_run_of_a_lane_is_not_overtaken(world: World) -> None:
    other = _make_tenant(world.urls["admin"])
    world.settings = dataclasses.replace(
        FAST, lanes={**FAST.lanes, "default": Lane(slots=1)}
    )
    # More than ``yield_turn`` moves back at once (50): with fewer nothing could
    # overtake, and this would show nothing.
    mine = [world.queue("free", device=str(n)) for n in range(60)]
    with world.tenant_runtime.tenant_session(other) as db:
        for n in range(3):
            tasks.enqueue_task(
                db, tenant_id=other, task="tests_tasks:free", args={"device": str(n)}
            )
    world.drive(_ended(world, *mine), world.supervisor(), seconds=150)
    assert {world.run(i).crash_count for i in mine} == {0}
    started = sorted(mine, key=lambda i: world.run(i).started_at)
    late = max(started.index(i) - n for n, i in enumerate(mine))
    assert late <= 3, late


def test_a_failed_run_ends_its_process(world: World) -> None:
    world.settings = dataclasses.replace(FAST, total_slots=1)
    supervisor = world.supervisor()
    first = world.queue("free")
    world.drive(_ended(world, first), supervisor)
    failed = world.queue("free", do="fail")
    world.drive(_ended(world, failed), supervisor)
    after = world.queue("free")
    world.drive(_ended(world, after), supervisor)
    assert world.run(first).result != world.run(after).result


def test_a_failed_run_runs_its_on_failed_task(world: World) -> None:
    run_id = world.queue("signalled", do="fail")
    supervisor = world.supervisor()
    wanted = f"ended:{run_id}:RuntimeError"
    world.drive(lambda: wanted in world.effects(), supervisor)
    assert world.status(run_id) == "failed"


def test_reported_progress_is_written_while_the_task_runs(world: World) -> None:
    run_id = world.queue("free", do="progress", seconds=5)
    supervisor = world.supervisor()
    world.drive(lambda: world.run(run_id).progress_done == 1, supervisor)
    assert world.status(run_id) == "running"
    world.drive(_ended(world, run_id), supervisor)
    run = world.run(run_id)
    assert (run.status, run.progress_done, run.progress_total) == ("succeeded", 3, 4)


def test_the_last_progress_of_a_failed_run_is_kept(world: World) -> None:
    run_id = world.queue("free", do="progress-and-fail")
    world.drive(_ended(world, run_id), world.supervisor())
    run = world.run(run_id)
    assert (run.status, run.progress_done, run.progress_total) == ("failed", 3, 4)


def test_a_failing_progress_write_leaves_the_task_succeeding(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[object] = []

    def broken(*args: object, **values: object) -> None:
        tried.append(values["done"])
        raise RuntimeError("cannot write")

    monkeypatch.setattr("dotmac_durable_timers.supervisor.record_progress", broken)
    run_id = world.queue("free", do="progress", seconds=1)
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor)
    assert tried and world.status(run_id) == "succeeded"
