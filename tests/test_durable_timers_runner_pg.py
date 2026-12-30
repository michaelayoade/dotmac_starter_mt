"""PostgreSQL proofs for the ``dotmac-durable-timers`` job runner.

Run on the hosted integration job (needs ``TEST_DATABASE_URL``). They reuse the
scratch-database fixture of ``test_durable_timers_isolation`` and drive the real
kernel relay worker with the real ``JobDispatchTransport``:

1. a due job fires once and arms its next generation in the same transaction;
2. two runners racing for one generation produce one execution;
3. a crash after the handler but before the commit retries with no double
   effect, under one idempotency key (the generation);
4. RLS isolation across tenants, and the dispatcher credential never reads
   tenant tables;
5. retry, backoff and the dead-letter path (audit row, health observation,
   reconciler re-arming);
6. DST and timezone-aware cron;
7. pause stops scheduling without losing the generation, resume re-arms;
8. run-now supersedes the live generation;
9. the built-in purge jobs.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import dotmac_durable_timers.dispatch as dispatch_module
import dotmac_durable_timers.jobs as jobs_module
import dotmac_durable_timers.supervisor as supervisor_module
import dotmac_kernel.audit_actions as audit_actions_module
import dotmac_kernel.outbox_event_types as outbox_types_module
import dotmac_kernel.source_applications as source_applications_module
import pytest
from dotmac_durable_timers import admin, builtin, execution, job_runs, worker
from dotmac_durable_timers.builtin import purge_published_outbox, purge_timer_history
from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.execution import JobRunSpec, recover_expired
from dotmac_durable_timers.health import JobDeadLetter
from dotmac_durable_timers.jobs import (
    JOB_DUE_EVENT,
    JobCatalogue,
    JobEntry,
    JobOutcome,
    JobRunContext,
    arm,
    arm_if_needed,
    jobs_to_arm,
)
from dotmac_durable_timers.limits import Lane, Retention, RunnerSettings
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.models import JobState, TaskRun, Timer, TimerRejection
from dotmac_durable_timers.rolecheck import RoleSplitError, verify_role_split
from dotmac_durable_timers.runner import JobRunner
from dotmac_durable_timers.service import purge_history
from dotmac_durable_timers.supervisor import Supervisor
from dotmac_kernel import audit_record
from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.child_process import ChildError
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.messaging.relay import (
    ClaimedEvent,
    RelayPolicy,
    claim_batch_by_type,
)
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.source_applications import install_host_application
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy import event as sa_event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    _superuser_url,
    _url_for,
    scratch,
)

PAST = datetime(2020, 1, 1, tzinfo=UTC)
NOW = datetime(2029, 1, 2, tzinfo=UTC)
MODULE = "tests_jobs"
EFFECT_ACTION = "durable_timers.job.run_now"  # a declared action reused as the effect


# ── handlers (addressed by import path from the JobSpecs below) ─────────────


@dataclass
class _Probe:
    calls: list[JobRunContext] = field(default_factory=list)
    visible_tenants: list[set[UUID]] = field(default_factory=list)
    jobs: list[str | None] = field(default_factory=list)
    fail: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


PROBE = _Probe()


def _effect(session: Session, scope: TenantScope, context: JobRunContext) -> None:
    """A durable effect inside the run's transaction, keyed by the generation."""
    write_audit_event(
        session,
        tenant_id=scope.tenant_id,
        actor_type="system",
        actor_id="tests",
        action=EFFECT_ACTION,
        entity_type="effect",
        entity_id=context.idempotency_key,
    )


def handler_ok(
    session: Session, scope: TenantScope, run_context: JobRunContext
) -> JobOutcome:
    with PROBE.lock:
        PROBE.calls.append(run_context)
    PROBE.jobs.append(getattr(audit_record._JOB.get(), "name", None))
    _effect(session, scope, run_context)
    states = set(session.scalars(select(JobState.tenant_id)))
    PROBE.visible_tenants.append(states | {scope.tenant_id})
    return JobOutcome(detail="done")


def handler_flaky(
    session: Session, scope: TenantScope, run_context: JobRunContext
) -> JobOutcome:
    _effect(session, scope, run_context)
    if PROBE.fail:
        raise RuntimeError("boom with a secret-looking detail")
    return JobOutcome()


def _spec(code: str, handler: str, **kwargs: object) -> JobSpec:
    kwargs.setdefault("interval_seconds", 3600)
    return JobSpec(
        code=code,
        handler=f"tests.test_durable_timers_runner_pg:{handler}",
        plane="tenant",
        **kwargs,  # type: ignore[arg-type]
    )


# ── a child that runs in this process ───────────────────────────────────────


class _Died(BaseException):
    """The process is gone: nothing below may catch it."""


class _Child:
    """Stands in for a worker process, so the supervisor itself drives the
    probe handlers and they can be observed. Real processes and real kills are
    covered by the supervisor and crash suites."""

    def __init__(self, env: SimpleNamespace) -> None:
        self._env = env
        self._replies: list[dict[str, object]] = []
        self._read, self._write = os.pipe()
        self.pid = 0

    def _reply(self, message: dict[str, object]) -> None:
        self._replies.append(message)
        os.write(self._write, b".")

    def send(self, header: dict[str, object], body: bytes = b"") -> None:
        if header["op"] == "load":
            self._reply({"op": "ready"})
            return
        message = json.loads(body)
        original = worker.finish_run
        dies = self._env.die > 0
        if dies:
            self._env.die -= 1

            def die(*args: object, **kwargs: object) -> bool:
                raise _Died()

            worker.finish_run = die  # the handler ran; nothing is committed
        try:
            outcome = worker.execute(
                self._env.tenant,
                self._env.catalogue,
                tenant_id=UUID(message["tenant_id"]),
                run_id=UUID(message["run_id"]),
                token=UUID(message["token"]),
                attempt=message["attempt"],
                kind=message["kind"],
                task=message["task"],
                args=message["args"],
            )
        except _Died:
            os.write(self._write, b".")  # end of stream: no reply
            return
        finally:
            worker.finish_run = original
        self._reply({"op": "done", **outcome})

    def receive(self, **_: object) -> tuple[dict[str, object], bytes]:
        os.read(self._read, 1)
        if not self._replies:
            raise ChildError("the child ended")
        return self._replies.pop(0), b""

    def fileno(self) -> int:
        return self._read

    def interrupt(self) -> None:
        pass

    def memory_used_bytes(self) -> int:
        return 0

    def kill(self) -> None:
        for fd in (self._read, self._write):
            if fd >= 0:
                os.close(fd)
        self._read = self._write = -1


def _work(env: SimpleNamespace) -> int:
    """One claim pass over the queued job runs, run to the end. Returns how
    many started; one that becomes due again waits for the next call."""
    settings = RunnerSettings(
        lanes={"default": Lane(slots=10)}, total_slots=10, lease_seconds=90
    )
    # What ``run.py`` installs for the runner's own process.
    execution.install_job_specs(
        {entry.key: entry.spec for entry in env.catalogue.entries()}
    )
    supervisor = Supervisor(
        tenant_runtime=env.tenant,
        dispatcher_session_factory=env.dispatcher.session_factory,
        child_env={},
        child_load={},
        settings_provider=lambda: settings,
        declared_lanes=(),
        health_sink=env.sink,
        runner_name="runner-1",
    )
    started = 0
    start = supervisor._start

    def counted(slot, claim):
        nonlocal started
        start(slot, claim)
        started += slot.run is not None

    supervisor._start = counted
    original = supervisor_module.ChildProcess
    supervisor_module.ChildProcess = SimpleNamespace(
        start=lambda *args, **kwargs: _Child(env)
    )
    try:
        supervisor.step(0.01)
        supervisor._claim = lambda: None
        deadline = time.monotonic() + 30
        while supervisor._claims or supervisor.busy:
            assert time.monotonic() < deadline, "a run did not end"
            supervisor.step(0.01)
    finally:
        supervisor_module.ChildProcess = original
        for slot in list(supervisor._slots):
            slot.child.kill()
    return started


def _runs(env: SimpleNamespace, tenant_id: UUID, entry: JobEntry) -> list[str]:
    with env.tenant.tenant_session(tenant_id) as db:
        return list(
            db.scalars(
                select(TaskRun.status)
                .where(TaskRun.task_code == entry.spec.code)
                .order_by(TaskRun.queued_at)
            )
        )


class _Sink:
    def __init__(self) -> None:
        self.dead: list[JobDeadLetter] = []

    def job_dead_lettered(self, dead_letter: JobDeadLetter) -> None:
        self.dead.append(dead_letter)


@pytest.fixture(autouse=True)
def _process_vocabularies() -> Iterator[None]:
    # Process-wide registries: put back whatever was installed, or every later
    # test in the session would see only this module's vocabulary.
    previous = (
        audit_actions_module._active_registry,
        outbox_types_module._active_registry,
        source_applications_module._host_application,
        dict(execution._job_specs),
    )
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests([timers_module]))
    install_audit_actions(AuditActionRegistry.from_manifests([timers_module]))
    install_host_application("dotmac_starter_mt")
    PROBE.calls.clear()
    PROBE.visible_tenants.clear()
    PROBE.jobs.clear()
    PROBE.fail = False
    yield
    audit_actions_module._active_registry = previous[0]
    outbox_types_module._active_registry = previous[1]
    source_applications_module._host_application = previous[2]
    execution._job_specs.clear()
    execution._job_specs.update(previous[3])


@pytest.fixture
def env(scratch) -> Iterator[SimpleNamespace]:  # noqa: F811
    tenant = DatabaseRuntime.from_urls(database_url=scratch["tenant"])
    dispatcher = DatabaseRuntime.from_urls(database_url=scratch["dispatcher"])
    admin_engine = create_engine(scratch["admin"], isolation_level="AUTOCOMMIT")
    ok = JobEntry(MODULE, _spec("ok", "handler_ok"))
    flaky = JobEntry(
        MODULE,
        _spec("flaky", "handler_flaky", max_attempts=2, backoff_seconds=(60,)),
    )
    cron = JobEntry(
        MODULE, _spec("nightly", "handler_ok", interval_seconds=None, cron="30 2 * * *")
    )
    catalogue = JobCatalogue([ok, flaky])
    sink = _Sink()
    transport = JobDispatchTransport(
        catalogue=catalogue, health=sink, clock=lambda: NOW
    )
    yield SimpleNamespace(
        scratch=scratch,
        tenant=tenant,
        dispatcher=dispatcher,
        admin=admin_engine,
        ok=ok,
        flaky=flaky,
        cron=cron,
        catalogue=catalogue,
        sink=sink,
        transport=transport,
        die=0,
    )
    for runtime in (tenant, dispatcher):
        runtime.engine.dispose()
        runtime.platform_engine.dispose()
    admin_engine.dispose()


def _arm(
    env: SimpleNamespace, tenant_id: UUID, entry: JobEntry, **kwargs: object
) -> None:
    kwargs.setdefault("due_at", PAST)
    with env.tenant.tenant_session(tenant_id) as db:
        arm(db, tenant_id=tenant_id, entry=entry, now=NOW, **kwargs)  # type: ignore[arg-type]


def _runner(
    env: SimpleNamespace,
    policy: RelayPolicy | None = None,
    supervisor: object = None,
) -> JobRunner:
    return JobRunner(
        catalogue=env.catalogue,
        transport=env.transport,
        dispatcher_session_factory=env.dispatcher.session_factory,
        tenant_runtime=env.tenant,
        worker_id="runner-1",
        clock=lambda: NOW,
        policy=policy or RelayPolicy(batch_size=10),
        supervisor=supervisor,  # type: ignore[arg-type]
    )


def _drain(env: SimpleNamespace, policy: RelayPolicy | None = None) -> int:
    """Deliver the due events, which queues runs, then run them. Returns how
    much was done: events delivered, or runs started when a retry needs none."""
    delivered = _runner(env, policy).drain_once()
    return max(delivered, _work(env))


def _round(env: SimpleNamespace, tenant_id: UUID) -> int:
    """The regular round for one organisation. Returns how many jobs it armed."""
    with env.tenant.tenant_session(tenant_id) as db:
        found = jobs_to_arm(db, tenant_id=tenant_id, catalogue=env.catalogue)
    armed = 0
    for entry in found:
        with env.tenant.tenant_session(tenant_id) as db:
            armed += arm_if_needed(db, tenant_id=tenant_id, entry=entry, now=NOW)
    return armed


def _timers(env: SimpleNamespace, tenant_id: UUID, entry: JobEntry) -> list[Timer]:
    with env.tenant.tenant_session(tenant_id) as db:
        rows = list(
            db.scalars(
                select(Timer)
                .where(Timer.entity_id == entry.spec.code)
                .order_by(Timer.generation)
            )
        )
        db.expunge_all()
    return rows


def _effects(env: SimpleNamespace, tenant_id: UUID) -> list[str]:
    with env.tenant.tenant_session(tenant_id) as db:
        return list(
            db.scalars(
                select(AuditEvent.entity_id).where(AuditEvent.entity_type == "effect")
            )
        )


def _state(env: SimpleNamespace, tenant_id: UUID, entry: JobEntry) -> JobState | None:
    with env.tenant.tenant_session(tenant_id) as db:
        state = db.scalar(select(JobState).where(JobState.job_code == entry.spec.code))
        if state is not None:
            db.expunge(state)
        return state


def _outbox_statuses(env: SimpleNamespace) -> list[str]:
    with env.admin.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT status FROM public.outbox_events "
                    "WHERE event_type = 'durable_timers.job_due.v1' ORDER BY created_at"
                )
            ).scalars()
        )


def _make_due_again(env: SimpleNamespace) -> None:
    with env.admin.connect() as connection:
        connection.execute(
            text(
                "UPDATE mod_timers.task_runs SET due_at = :past "
                "WHERE status = 'waiting'"
            ),
            {"past": PAST},
        )
        connection.execute(
            text(
                "UPDATE public.outbox_events SET available_at = :past "
                "WHERE status = 'pending' "
                "AND event_type LIKE 'durable_timers.task_due.%'"
            ),
            {"past": PAST},
        )


# ── 1. due fire ─────────────────────────────────────────────────────────────


def test_a_due_job_fires_once_and_schedules_the_next_generation(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)

    assert _drain(env) == 1

    assert [c.generation for c in PROBE.calls] == [1]
    assert PROBE.jobs == [f"{MODULE}.ok"]  # the audit's actor while it runs
    assert PROBE.calls[0].idempotency_key == f"{tenant_id}:{MODULE}:ok:1"
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [(1, "fired"), (2, "scheduled")]
    assert rows[1].due_at == NOW + timedelta(seconds=3600)
    state = _state(env, tenant_id, env.ok)
    assert state is not None and state.last_outcome == "ok"
    assert state.last_generation == 1 and state.consecutive_failures == 0
    assert _outbox_statuses(env)[0] == "sent"
    # Nothing else is due: the next generation is in the future.
    assert _drain(env) == 0
    assert len(PROBE.calls) == 1


# ── 2. racing runners ───────────────────────────────────────────────────────


def test_two_runners_racing_one_generation_execute_it_once(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    dispatcher_db = env.dispatcher.session_factory()
    try:
        (claimed,) = claim_batch_by_type(
            dispatcher_db, worker_id="runner-1", event_types=(JOB_DUE_EVENT,)
        )
        dispatcher_db.commit()
    finally:
        dispatcher_db.close()

    barrier = threading.Barrier(2)

    def deliver() -> None:
        # Two runners holding the same event (a reclaimed stale lease).
        db = env.tenant.session_factory()
        try:
            db.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant_id)},
            )
            barrier.wait()
            env.transport.deliver(claimed, db)
            db.commit()
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in [pool.submit(deliver), pool.submit(deliver)]:
            future.result()

    assert _work(env) == 1
    assert len(PROBE.calls) == 1
    assert _effects(env, tenant_id) == [f"{tenant_id}:{MODULE}:ok:1"]
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [(1, "fired"), (2, "scheduled")]
    with env.tenant.tenant_session(tenant_id) as db:
        stale = db.scalar(select(func.count()).select_from(TimerRejection))
    assert stale == 1  # the loser was recorded as stale, ran nothing


def test_a_late_reclaim_racing_the_running_job_waits_and_does_nothing(env) -> None:
    """The second holder of the event blocks on the identity lock until the first
    commits, then finds the job already queued."""
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    claimed = _claim_one(env)
    first = env.tenant.session_factory()
    try:
        first.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_id)},
        )
        env.transport.deliver(claimed, first)  # holds the lock, not committed
        with ThreadPoolExecutor(max_workers=1) as pool:
            late = pool.submit(_deliver_as_reclaimed, env, claimed)
            time.sleep(1)
            first.commit()
            late.result(timeout=30)
    finally:
        first.close()

    assert _work(env) == 1
    assert len(PROBE.calls) == 1 and env.sink.dead == []
    assert _effects(env, tenant_id) == [f"{tenant_id}:{MODULE}:ok:1"]


def _wait_for_a_lock(db) -> None:
    """Until another transaction of this database waits for a lock."""
    waits = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 20
    while not db.scalar(waits):
        assert time.monotonic() < deadline, "nobody waited"
        time.sleep(0.05)
        # The view is read once per transaction.
        db.execute(text("SELECT pg_stat_clear_snapshot()"))


@pytest.mark.parametrize("asked", ["run now", "new schedule"])
def test_a_request_made_during_a_delivery_waits_for_it(
    env, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """Neither ends in a deadlock: the request waits, then plans the next run."""
    # On the database's clock: whether a run is due is asked of it.
    now = datetime.now(UTC)
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    claimed = _claim_one(env)
    plan, pressed = dispatch_module.arm, []

    def press() -> None:
        with env.tenant.tenant_session(tenant_id) as db:
            job = {"tenant_id": tenant_id, "entry": env.ok, "now": now}
            if asked == "run now":
                admin.run_now(db, **job)
            else:
                admin.set_schedule(db, interval_seconds=600, **job)

    with ThreadPoolExecutor(max_workers=1) as pool:

        def planning(db, **values):
            """The delivery has accepted its generation; now it is pressed."""
            pressed.append(pool.submit(press))
            _wait_for_a_lock(db)
            return plan(db, **{**values, "now": now, "after": now})

        monkeypatch.setattr(dispatch_module, "arm", planning)
        with env.tenant.tenant_session(tenant_id) as db:
            env.transport.deliver(claimed, db)
        pressed[0].result(timeout=20)
    rows = _timers(env, tenant_id, env.ok)
    assert [r.status for r in rows] == ["fired", "superseded", "scheduled"]
    wait = 0 if asked == "run now" else 600
    assert rows[-1].due_at == now + timedelta(seconds=wait)


# ── 3. crash before commit ──────────────────────────────────────────────────


def test_a_crash_after_the_handler_before_commit_retries_with_no_double_effect(
    env,
) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    claimed = _claim_one(env)
    db = env.tenant.session_factory()
    try:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_id)},
        )
        env.transport.deliver(claimed, db)
        db.rollback()  # the runner died before the commit
    finally:
        db.close()
    assert _runs(env, tenant_id, env.ok) == []
    assert [r.status for r in _timers(env, tenant_id, env.ok)] == ["scheduled"]

    _deliver_as_reclaimed(env, claimed)  # the relay's redelivery
    env.die = 1
    assert _work(env) == 1
    assert len(PROBE.calls) == 1  # the handler did run ...
    assert _effects(env, tenant_id) == []  # ... but nothing of it survived
    assert _runs(env, tenant_id, env.ok) == ["waiting"]

    _deliver_as_reclaimed(env, claimed)  # a further duplicate delivery
    _make_due_again(env)
    assert _work(env) == 1
    assert len(PROBE.calls) == 2
    assert {c.idempotency_key for c in PROBE.calls} == {f"{tenant_id}:{MODULE}:ok:1"}
    assert _effects(env, tenant_id) == [f"{tenant_id}:{MODULE}:ok:1"]
    assert _runs(env, tenant_id, env.ok) == ["succeeded"]
    assert [r.status for r in _timers(env, tenant_id, env.ok)] == [
        "fired",
        "scheduled",
    ]


# ── 4. RLS isolation ────────────────────────────────────────────────────────


def test_each_tenant_run_sees_only_its_own_rows_and_dispatcher_reads_none(
    env,
) -> None:
    first = _make_tenant(env.scratch["admin"])
    second = _make_tenant(env.scratch["admin"])
    for tenant_id in (first, second):
        _arm(env, tenant_id, env.ok)
        with env.tenant.tenant_session(tenant_id) as db:
            admin.pause(db, tenant_id=tenant_id, entry=env.flaky, now=NOW, actor="t")

    assert _drain(env) == 2
    assert {c.tenant_id for c in PROBE.calls} == {first, second}
    for run_context, visible in zip(PROBE.calls, PROBE.visible_tenants, strict=True):
        assert visible == {run_context.tenant_id}
    assert sorted(_effects(env, first)) == [f"{first}:{MODULE}:ok:1"]
    assert sorted(_effects(env, second)) == [f"{second}:{MODULE}:ok:1"]

    dispatcher_db = env.dispatcher.session_factory()
    try:
        with pytest.raises(DBAPIError):
            dispatcher_db.execute(text("SELECT count(*) FROM mod_timers.timers"))
    finally:
        dispatcher_db.rollback()
        dispatcher_db.close()


# ── 5. retry, backoff, dead letter ──────────────────────────────────────────


def test_failures_back_off_then_dead_letter_with_audit_and_health(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    PROBE.fail = True
    _arm(env, tenant_id, env.flaky)

    assert _drain(env) == 1  # attempt 1 fails -> held for backoff, not charged
    assert _runs(env, tenant_id, env.flaky) == ["waiting"]
    assert _effects(env, tenant_id) == []  # the failed run's writes were undone
    # The next generation is armed when this one is queued.
    armed = [(1, "fired"), (2, "scheduled")]
    rows = _timers(env, tenant_id, env.flaky)
    assert [(r.generation, r.status) for r in rows] == armed
    state = _state(env, tenant_id, env.flaky)
    assert state is not None
    assert (state.last_outcome, state.consecutive_failures) == ("failed", 1)
    assert state.last_detail == "RuntimeError"  # type name only, never the message
    assert env.sink.dead == []

    assert _drain(env) == 0  # not yet due again
    _make_due_again(env)
    assert _drain(env) == 1  # attempt 2 = max_attempts -> dead letter

    assert _runs(env, tenant_id, env.flaky) == ["failed"]
    state = _state(env, tenant_id, env.flaky)
    assert state is not None
    assert state.last_outcome == "dead_letter" and state.dead_lettered_at is not None
    assert state.dead_letter_generation == 1
    with env.tenant.tenant_session(tenant_id) as db:
        audit_rows = list(
            db.scalars(
                select(AuditEvent).where(
                    AuditEvent.action == "durable_timers.job.dead_letter"
                )
            )
        )
        assert len(audit_rows) == 1
        assert audit_rows[0].entity_id == f"{MODULE}:flaky"
        assert audit_rows[0].is_success is False
    assert len(env.sink.dead) == 1
    assert env.sink.dead[0].tenant_id == tenant_id
    assert env.sink.dead[0].attempts == 2 and env.sink.dead[0].generation == 1

    # No staff queue: the job goes on by itself, and a reconcile adds nothing.
    _round(env, tenant_id)
    rows = _timers(env, tenant_id, env.flaky)
    assert [(r.generation, r.status) for r in rows] == armed


def test_the_regular_round_and_the_history_purge_do_not_deadlock(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An organisation back after a long pause: every job is planned anew while
    the purge deletes its last generations, the oldest first."""
    tenant_id = _make_tenant(env.scratch["admin"])
    runner = _runner(env)
    assert runner.reconcile() >= 2
    planned: list[str] = []
    plan = jobs_module.arm

    def purge() -> int:
        with env.tenant.tenant_session(tenant_id) as db:
            return purge_history(
                db, scope=TenantScope(tenant_id), before=NOW, limit=1000
            )

    # What is planned first expires last, so the purge comes to it last.
    with env.admin.connect() as connection:
        order = [e.spec.code for e in env.catalogue.on(platform=False)]
        for place, code in enumerate(order):
            connection.execute(
                text(
                    "UPDATE mod_timers.timers SET status = 'canceled', "
                    "canceled_at = :at, "
                    "expires_at = :at WHERE tenant_id = :t AND entity_id = :code"
                ),
                {"at": NOW - timedelta(days=1 + place), "t": tenant_id, "code": code},
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        purging = []

        def planning(db, **values):
            result = plan(db, **values)
            planned.append(values["entry"].spec.code)
            if len(planned) == 1:
                purging.append(pool.submit(purge))
                _wait_for_a_lock(db)
            return result

        monkeypatch.setattr(jobs_module, "arm", planning)
        assert runner.reconcile() == len(order)
        assert runner.last_reconcile_failures == 0
        assert purging[0].result(timeout=20) == len(order)
    assert planned == order


def test_two_runners_with_another_order_of_jobs_do_not_deadlock(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each has just armed the job the other comes to next."""
    tenant_id = _make_tenant(env.scratch["admin"])
    entries = env.catalogue.on(platform=False)
    runners = []
    for order in (entries, entries[::-1]):
        env.catalogue = JobCatalogue(order)
        runners.append(_runner(env))
    plan = jobs_module.arm
    both = threading.Barrier(2)
    first = threading.local()

    def arming(db, **values):
        result = plan(db, **values)
        if not getattr(first, "done", False):
            first.done = True
            both.wait(timeout=20)
        return result

    monkeypatch.setattr(jobs_module, "arm", arming)
    with ThreadPoolExecutor(max_workers=2) as pool:
        armed = list(pool.map(lambda runner: runner.reconcile(), runners))
    assert armed == [1, 1]
    assert [runner.last_reconcile_failures for runner in runners] == [0, 0]
    for entry in entries:
        rows = _timers(env, tenant_id, entry)
        assert [(row.generation, row.status) for row in rows] == [(1, "scheduled")]


@pytest.mark.parametrize("fault", [SystemExit, RuntimeError])
def test_a_round_goes_past_a_job_that_fails_and_the_next_finishes_it(
    env, monkeypatch: pytest.MonkeyPatch, fault: type[BaseException]
) -> None:
    """The third of five jobs fails: a stopped runner leaves the last two to the
    next round, a job that only fails itself holds nobody back."""
    env.catalogue = JobCatalogue(
        [JobEntry(MODULE, _spec(f"job{n}", "handler_ok")) for n in range(5)]
    )
    tenant_id = _make_tenant(env.scratch["admin"])
    entries = env.catalogue.on(platform=False)
    runner = _runner(env)
    plan = jobs_module.arm

    def planned() -> list[list[tuple[int, str]]]:
        return [
            [(row.generation, row.status) for row in _timers(env, tenant_id, entry)]
            for entry in entries
        ]

    def fails(db, **values):
        result = plan(db, **values)
        if values["entry"] == entries[2]:
            raise fault("the third job")
        return result

    once = [(1, "scheduled")]
    with monkeypatch.context() as patched:
        patched.setattr(jobs_module, "arm", fails)
        if fault is SystemExit:
            with pytest.raises(SystemExit):
                runner.reconcile()
            assert planned() == [once, once, [], [], []]
        else:
            assert runner.reconcile() == 4
            assert runner.last_reconcile_failures == 1
            assert planned() == [once, once, [], once, once]
            assert runner.reconcile() == 0  # it keeps failing, and is seen to
            assert runner.last_reconcile_failures == 1

    assert runner.reconcile() == (3 if fault is SystemExit else 1)
    assert runner.last_reconcile_failures == 0
    assert planned() == [once] * 5
    assert runner.reconcile() == 0
    assert planned() == [once] * 5  # nothing twice


def test_a_quiet_round_asks_as_little_for_many_jobs_as_for_a_few(env) -> None:
    """The round comes every half minute, for every organisation."""
    _make_tenant(env.scratch["admin"])
    asked: list[str] = []

    def count(conn, cursor, statement, *args) -> None:
        asked.append(statement)

    queries = []
    for jobs in (2, 40):
        env.catalogue = JobCatalogue(
            [JobEntry(MODULE, _spec(f"job{n}", "handler_ok")) for n in range(jobs)]
        )
        runner = _runner(env)
        assert runner.reconcile() > 0
        asked.clear()
        sa_event.listen(Engine, "before_cursor_execute", count)
        try:
            assert runner.reconcile() == 0
        finally:
            sa_event.remove(Engine, "before_cursor_execute", count)
        assert runner.last_reconcile_failures == 0
        queries.append(len(asked))
    assert queries[0] == queries[1], queries


# ── 6. DST / timezone cron ──────────────────────────────────────────────────


def test_cron_is_evaluated_in_the_tenant_timezone_across_dst(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    new_york = ZoneInfo("America/New_York")
    monkeypatch.setattr(jobs_module, "tenant_timezone", lambda db, tenant: new_york)

    def due_after(after: datetime) -> datetime:
        with env.tenant.tenant_session(tenant_id) as db:
            return arm(
                db, tenant_id=tenant_id, entry=env.cron, now=after, after=after
            ).due_at

    # Spring forward (2029-03-11): 02:30 does not exist; it runs once, shifted.
    assert due_after(datetime(2029, 3, 11, 6, 0, tzinfo=UTC)) == datetime(
        2029, 3, 11, 7, 30, tzinfo=UTC
    )
    # Ordinary winter day: 02:30 EST is 07:30 UTC.
    assert due_after(datetime(2029, 1, 10, 0, 0, tzinfo=UTC)) == datetime(
        2029, 1, 10, 7, 30, tzinfo=UTC
    )
    # A summer day: 02:30 EDT is 06:30 UTC.
    assert due_after(datetime(2029, 7, 10, 0, 0, tzinfo=UTC)) == datetime(
        2029, 7, 10, 6, 30, tzinfo=UTC
    )
    # Fall back (2029-11-04): 01:30 happens twice; a 01:30 job runs once, at the
    # first pass, and the repeated hour does not fire it again.
    cron_once = JobEntry(
        MODULE, _spec("late", "handler_ok", interval_seconds=None, cron="30 1 * * *")
    )
    with env.tenant.tenant_session(tenant_id) as db:
        first = arm(
            db,
            tenant_id=tenant_id,
            entry=cron_once,
            now=datetime(2029, 11, 4, 4, 0, tzinfo=UTC),
        ).due_at
    assert first == datetime(2029, 11, 4, 5, 30, tzinfo=UTC)
    with env.tenant.tenant_session(tenant_id) as db:
        second = arm(db, tenant_id=tenant_id, entry=cron_once, now=first).due_at
    assert second == datetime(2029, 11, 5, 6, 30, tzinfo=UTC)


# ── 7. pause ────────────────────────────────────────────────────────────────


def test_pause_stops_scheduling_without_losing_the_generation(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    with env.tenant.tenant_session(tenant_id) as db:
        assert admin.pause(db, tenant_id=tenant_id, entry=env.ok, now=NOW, actor="u")
        assert not admin.pause(
            db, tenant_id=tenant_id, entry=env.ok, now=NOW, actor="u"
        )
        with pytest.raises(ConflictError):
            admin.run_now(db, tenant_id=tenant_id, entry=env.ok, now=NOW)

    assert _drain(env) == 1
    assert PROBE.calls == []  # the handler never ran
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [(1, "scheduled")]
    state = _state(env, tenant_id, env.ok)
    assert state is not None
    assert state.paused and state.last_outcome == "skipped_paused"

    # Only the flaky job; the paused one is left alone.
    assert _round(env, tenant_id) == 1
    assert len(_timers(env, tenant_id, env.ok)) == 1

    with env.tenant.tenant_session(tenant_id) as db:
        assert admin.resume(db, tenant_id=tenant_id, entry=env.ok, now=NOW)
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [
        (1, "superseded"),
        (2, "scheduled"),
    ]
    state = _state(env, tenant_id, env.ok)
    assert state is not None and not state.paused


# ── 8. run now ──────────────────────────────────────────────────────────────


def test_run_now_supersedes_the_live_generation_and_runs_it(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok, due_at=NOW + timedelta(days=1))
    assert _drain(env) == 0

    with env.tenant.tenant_session(tenant_id) as db:
        scheduled = admin.run_now(db, tenant_id=tenant_id, entry=env.ok, now=PAST)
    assert scheduled.generation == 2

    assert _drain(env) == 1
    assert [c.generation for c in PROBE.calls] == [2]
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [
        (1, "superseded"),
        (2, "fired"),
        (3, "scheduled"),
    ]


# ── 9. built-in purge jobs ──────────────────────────────────────────────────


def test_builtin_purges_delete_only_expired_terminal_rows(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    assert _drain(env) == 1  # two `sent` rows (due, wake-up), one fired generation
    with env.admin.connect() as connection:
        connection.execute(
            text(
                "UPDATE public.outbox_events SET sent_at = :past WHERE status = 'sent'"
            ),
            {"past": PAST},
        )
    context = JobRunContext(
        tenant_id=tenant_id,
        module_code="durable_timers",
        job_code="purge",
        generation=1,
        timer_id=UUID(int=0),
        idempotency_key="k",
        attempt=1,
        scheduled_for=NOW,
        started_at=NOW + timedelta(days=60),
    )
    scope = TenantScope(tenant_id)
    with env.tenant.tenant_session(tenant_id) as db:
        assert purge_published_outbox(db, scope, context).counters["deleted"] == 2
        assert purge_timer_history(db, scope, context).counters["deleted"] == 1
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [(2, "scheduled")]


def _old_generations(env: SimpleNamespace, tenant_id: UUID, count: int) -> None:
    """One planned time and ``count`` ended ones, expiring a day after another."""
    _arm(env, tenant_id, env.ok, due_at=NOW + timedelta(days=1))
    with env.admin.connect() as connection:
        connection.execute(
            text(
                "INSERT INTO mod_timers.timers (id, tenant_id, owner, entity_kind, "
                "entity_id, purpose, generation, status, due_at, output_event_type, "
                "outbox_event_id, recorded_at, canceled_at, expires_at) "
                "SELECT gen_random_uuid(), tenant_id, owner, entity_kind, entity_id, "
                "purpose, 1 + n, 'canceled', due_at, output_event_type, "
                "gen_random_uuid(), recorded_at, recorded_at, "
                "CAST(:now AS timestamptz) + n * interval '1 day' "
                "FROM mod_timers.timers, generate_series(1, :count) n"
            ),
            {"now": NOW, "count": count},
        )


def test_the_history_purge_goes_on_until_it_has_caught_up(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However many batches that takes: a busy deployment plans more in a day
    than any fixed number of batches would delete."""
    monkeypatch.setattr(builtin, "PURGE_BATCH", 2)
    tenant_id = _make_tenant(env.scratch["admin"])
    _old_generations(env, tenant_id, 70)
    with env.tenant.tenant_session(tenant_id) as db:
        outcome = purge_timer_history(
            db, TenantScope(tenant_id), _purge_context(tenant_id)
        )
    assert outcome.counters == {"deleted": 59}  # expired before day 60
    left = [row.generation for row in _timers(env, tenant_id, env.ok)]
    assert left == [1, *range(61, 72)]  # the planned one and what has not expired


def test_a_purge_out_of_time_keeps_its_work_and_says_it_is_behind(
    env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(builtin, "PURGE_BATCH", 2)
    tenant_id = _make_tenant(env.scratch["admin"])
    _old_generations(env, tenant_id, 9)

    def purge(retention: Retention = Retention()) -> dict[str, int]:
        context = replace(_purge_context(tenant_id), retention=retention)
        with env.tenant.tenant_session(tenant_id) as db:
            return dict(
                purge_timer_history(db, TenantScope(tenant_id), context).counters
            )

    assert purge(Retention(purge_seconds=1e-9)) == {"deleted": 2, "behind": 1}
    assert "is behind: purged 2" in caplog.text
    assert len(_timers(env, tenant_id, env.ok)) == 8  # kept, not undone
    assert purge() == {"deleted": 7}


def test_a_purge_stops_itself_before_its_time_limit() -> None:
    for spec in builtin.BUILTIN_JOBS:
        limits = JobRunSpec.of(spec)
        assert Retention().purge_seconds <= limits.soft_limit_seconds / 2, spec.code


@pytest.mark.parametrize("back", ["resume", "run_now", "round"])
def test_a_job_whose_history_is_gone_keeps_counting(env, back: str) -> None:
    """A number used again would repeat an ``idempotency_key``."""
    tenant_id = _make_tenant(env.scratch["admin"])
    for _ in range(3):
        _arm(env, tenant_id, env.ok)
        assert _drain(env) == 1
    state = _state(env, tenant_id, env.ok)
    assert state is not None
    last = state.last_generation
    assert last is not None and last > 1
    with env.admin.connect() as connection:
        connection.execute(text("DELETE FROM mod_timers.timers"))
        if back == "resume":
            connection.execute(text("UPDATE mod_timers.job_states SET paused = true"))
    with env.tenant.tenant_session(tenant_id) as db:
        if back == "resume":
            assert admin.resume(db, tenant_id=tenant_id, entry=env.ok, now=NOW)
        elif back == "run_now":
            admin.run_now(db, tenant_id=tenant_id, entry=env.ok, now=NOW)
        else:
            arm_if_needed(db, tenant_id=tenant_id, entry=env.ok, now=NOW)
    assert [r.generation for r in _timers(env, tenant_id, env.ok)] == [last + 1]


def test_the_runner_plans_with_the_history_retention_of_its_settings(env) -> None:
    """Both roads: the regular round, and the next time after a delivery."""
    kept = RunnerSettings(retention=Retention(timer_history_seconds=3600))
    tenant_id = _make_tenant(env.scratch["admin"])
    supervisor = SimpleNamespace(settings=kept, keep_alive=lambda: None)
    runner = _runner(env, supervisor=supervisor)
    runner.reconcile()
    _arm(env, tenant_id, env.ok)
    env.transport._settings = lambda: kept
    assert _drain(env) == 1
    ours = _timers(env, tenant_id, env.ok)
    assert [(r.expires_at - r.recorded_at).total_seconds() for r in ours] == [
        3600,  # the round
        14 * 86_400,  # this test's own, with the default
        3600,  # after the delivery
    ]


# ── R2 follow-ups ───────────────────────────────────────────────────────────


class _RaisingSink:
    def job_dead_lettered(self, dead_letter: JobDeadLetter) -> None:
        raise ConnectionError("alerting channel is down")


def _fail_twice_to_dead(env: SimpleNamespace, tenant_id: UUID) -> None:
    PROBE.fail = True
    _arm(env, tenant_id, env.flaky)
    assert _drain(env) == 1
    _make_due_again(env)
    assert _drain(env) == 1


def test_a_failing_health_sink_does_not_keep_the_dead_event_claimed(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    env.sink = _RaisingSink()
    _fail_twice_to_dead(env, tenant_id)

    # The sink error was contained: the run is recorded failed, not left to be
    # recovered and run again every lease period.
    assert _runs(env, tenant_id, env.flaky) == ["failed"]
    state = _state(env, tenant_id, env.flaky)
    assert state is not None and state.last_outcome == "dead_letter"
    with env.tenant.tenant_session(tenant_id) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "durable_timers.job.dead_letter")
            )
            == 1
        )


def test_an_already_dead_lettered_event_is_never_run_again(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _fail_twice_to_dead(env, tenant_id)
    state = _state(env, tenant_id, env.flaky)
    assert state is not None and state.dead_letter_event_id is not None
    with env.admin.connect() as connection:
        event_id, payload = connection.execute(
            text(
                "SELECT id, payload FROM public.outbox_events "
                "WHERE event_type = 'durable_timers.job_due.v1' AND status = 'sent'"
            )
        ).one()
    event = ClaimedEvent(
        id=event_id,
        tenant_id=tenant_id,
        event_type="durable_timers.job_due.v1",
        payload=payload,
        attempts=0,
        correlation_id=None,
        last_error=None,
    )
    PROBE.fail = False
    _deliver_as_reclaimed(env, event)
    assert _work(env) == 0
    assert _runs(env, tenant_id, env.flaky) == ["failed"]
    assert _effects(env, tenant_id) == []  # the handler did not run again


def test_a_lost_run_wake_up_arriving_after_the_rewrite_runs_it_once(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    runner = JobRunner(
        catalogue=env.catalogue,
        transport=env.transport,
        dispatcher_session_factory=env.dispatcher.session_factory,
        tenant_runtime=env.tenant,
        worker_id="runner-1",
        clock=lambda: NOW,
    )
    runner.drain_once()
    assert _runs(env, tenant_id, env.ok) == ["queued"]
    admin_engine = create_engine(env.scratch["admin"])
    with admin_engine.begin() as conn:
        (taken,) = conn.execute(
            text(
                "UPDATE public.outbox_events SET status = 'sent' "
                "WHERE event_type LIKE 'durable_timers.task_due.%' RETURNING id"
            )
        ).one()
    runner.reconcile()
    with admin_engine.begin() as conn:
        conn.execute(
            text("UPDATE public.outbox_events SET status = 'pending' WHERE id = :i"),
            {"i": taken},
        )
    admin_engine.dispose()
    for _ in range(3):
        _work(env)
    assert _runs(env, tenant_id, env.ok) == ["succeeded"]
    assert len(_effects(env, tenant_id)) == 1


def _claim_one(env: SimpleNamespace) -> ClaimedEvent:
    dispatcher_db = env.dispatcher.session_factory()
    try:
        (claimed,) = claim_batch_by_type(
            dispatcher_db, worker_id="runner-1", event_types=(JOB_DUE_EVENT,)
        )
        dispatcher_db.commit()
    finally:
        dispatcher_db.close()
    return claimed


def _deliver_as_reclaimed(env: SimpleNamespace, event: ClaimedEvent) -> None:
    db = env.tenant.session_factory()
    try:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(event.tenant_id)},
        )
        env.transport.deliver(replace(event, attempts=5), db)
        db.commit()
    finally:
        db.close()


def test_a_job_that_already_ran_is_not_dead_lettered_by_a_late_reclaim(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.flaky)
    claimed = _claim_one(env)
    db = env.tenant.session_factory()
    try:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_id)},
        )
        env.transport.deliver(claimed, db)
        db.commit()
    finally:
        db.close()

    _deliver_as_reclaimed(env, claimed)

    assert _work(env) == 1
    assert len(_effects(env, tenant_id)) == 1 and env.sink.dead == []


def test_a_job_that_never_finished_is_not_run_past_its_limit(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    env.die = 10  # its process dies every time
    assert _drain(env) == 1
    for _ in range(2):
        _make_due_again(env)
        assert _work(env) == 1
    assert _work(env) == 0

    assert env.die == 7 and _effects(env, tenant_id) == []
    assert _runs(env, tenant_id, env.ok) == ["failed"]
    state = _state(env, tenant_id, env.ok)
    assert state is not None and state.last_outcome == "dead_letter"
    assert [d.error for d in env.sink.dead] == ["CrashLimit"]


def test_a_purged_outbox_row_means_the_job_is_armed_again(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok, due_at=NOW + timedelta(days=1))
    with env.admin.connect() as connection:
        connection.execute(text("DELETE FROM public.outbox_events"))
    assert _round(env, tenant_id) >= 1
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [
        (1, "superseded"),
        (2, "scheduled"),
    ]


def test_the_database_role_split_is_read_back_not_assumed(env) -> None:
    tenant, dispatcher = verify_role_split(
        tenant_factory=env.tenant.session_factory,
        dispatcher_factory=env.dispatcher.session_factory,
    )
    assert (tenant.name, dispatcher.name) == ("app_user", "outbox_dispatcher")
    assert not tenant.superuser and not tenant.bypass_rls

    with pytest.raises(RoleSplitError, match="must differ"):
        verify_role_split(
            tenant_factory=env.tenant.session_factory,
            dispatcher_factory=env.tenant.session_factory,
        )
    privileged = DatabaseRuntime.from_urls(database_url=env.scratch["admin"])
    try:
        with pytest.raises(RoleSplitError, match=r"BYPASSRLS|superuser"):
            verify_role_split(
                tenant_factory=privileged.session_factory,
                dispatcher_factory=env.dispatcher.session_factory,
            )
    finally:
        privileged.engine.dispose()
        privileged.platform_engine.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT count(*) FROM mod_timers.timers",
        "SELECT count(*) FROM mod_timers.job_states",
        "SELECT count(*) FROM public.tenants",
        "SELECT count(*) FROM public.outbox_events",
        "SELECT count(*) FROM public.audit_events",
    ],
)
def test_the_dispatcher_credential_reads_no_tenant_or_module_table(
    env, statement: str
) -> None:
    db = env.dispatcher.session_factory()
    try:
        with pytest.raises(DBAPIError):
            db.execute(text(statement))
    finally:
        db.close()


def test_an_inactive_tenant_runs_nothing_and_arms_nothing(env) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    with env.admin.connect() as connection:
        connection.execute(
            text("UPDATE public.tenants SET is_active = false WHERE id = :id"),
            {"id": tenant_id},
        )
    assert _drain(env) == 1
    assert PROBE.calls == []
    rows = _timers(env, tenant_id, env.ok)
    assert [(r.generation, r.status) for r in rows] == [(1, "scheduled")]
    assert _outbox_statuses(env) == ["sent"]


# ── typed claim: foreign events are never claimed ───────────────────────────

FOREIGN_EVENT = "tests.foreign_module.thing_due.v1"


def test_a_foreign_outbox_event_is_never_claimed_and_is_left_for_its_own_relay(
    env,
) -> None:
    from dotmac_kernel.messaging.outbox import enqueue_event

    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    with env.tenant.tenant_session(tenant_id) as db:
        pending = enqueue_event(
            db, tenant_id=tenant_id, event_type=FOREIGN_EVENT, payload={"k": 1}
        )
        pending.available_at = PAST
        stale = enqueue_event(
            db, tenant_id=tenant_id, event_type=FOREIGN_EVENT, payload={"k": 2}
        )
        stale.available_at = PAST
        stale_id, pending_id = stale.id, pending.id
    with env.admin.connect() as connection:
        # A foreign row whose lease went stale: the reclaim arm must not take it.
        connection.execute(
            text(
                "UPDATE public.outbox_events SET status = 'claimed', "
                "leased_by = 'other-relay', leased_at = :old WHERE id = :id"
            ),
            {"old": PAST, "id": stale_id},
        )

    assert _drain(env) == 1  # only the job event
    assert [c.generation for c in PROBE.calls] == [1]
    assert _drain(env) == 0  # nothing else is claimable by this runner

    with env.admin.connect() as connection:
        rows = {
            row.id: row
            for row in connection.execute(
                text(
                    "SELECT id, status, attempts, leased_by, last_error "
                    "FROM public.outbox_events WHERE event_type = :t"
                ),
                {"t": FOREIGN_EVENT},
            )
        }
    assert (rows[pending_id].status, rows[pending_id].attempts) == ("pending", 0)
    assert rows[pending_id].leased_by is None and rows[pending_id].last_error is None
    assert (rows[stale_id].status, rows[stale_id].leased_by) == (
        "claimed",
        "other-relay",
    )
    with env.tenant.tenant_session(tenant_id) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.action == "durable_timers.job.dead_letter")
            )
            == 0
        )


# ── R2 r2 fixes: N1 purge scope, N3 positive role identity, N5 exhausted ────


def _purge_context(tenant_id: UUID) -> JobRunContext:
    return JobRunContext(
        tenant_id=tenant_id,
        module_code="durable_timers",
        job_code="purge",
        generation=1,
        timer_id=UUID(int=0),
        idempotency_key="k",
        attempt=1,
        scheduled_for=NOW,
        started_at=NOW + timedelta(days=60),
    )


def test_the_outbox_purge_never_deletes_another_modules_sent_rows(env) -> None:
    from dotmac_kernel.messaging.outbox import enqueue_event

    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.ok)
    assert _drain(env) == 1  # one settled job_due row of our own
    with env.tenant.tenant_session(tenant_id) as db:
        foreign = enqueue_event(
            db, tenant_id=tenant_id, event_type=FOREIGN_EVENT, payload={"k": 1}
        )
        foreign_id = foreign.id
    with env.admin.connect() as connection:
        connection.execute(
            text(
                "UPDATE public.outbox_events SET status = 'sent', sent_at = :past "
                "WHERE status = 'sent' OR id = :foreign"
            ),
            {"past": PAST, "foreign": foreign_id},
        )
    with env.tenant.tenant_session(tenant_id) as db:
        outcome = purge_published_outbox(
            db, TenantScope(tenant_id), _purge_context(tenant_id)
        )
    assert outcome.counters["deleted"] == 2
    with env.admin.connect() as connection:
        remaining = list(
            connection.execute(
                text(
                    "SELECT event_type, status FROM public.outbox_events "
                    "WHERE status = 'sent'"
                )
            )
        )
    # Our own settled row is gone; the foreign settled row survives (the next
    # generation's pending job_due row is not `sent` and is not counted).
    assert [(row.event_type, row.status) for row in remaining] == [
        (FOREIGN_EVENT, "sent")
    ]


@pytest.fixture
def login_roles(env) -> Iterator[object]:
    """Create separate LOGIN roles (cluster-level) and drop them afterwards."""
    server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
    dbname = env.scratch["admin"].rpartition("/")[2]
    created: list[str] = []

    def make(*member_of: str, noinherit: bool = False) -> str:
        import uuid

        name = f"jr_login_{uuid.uuid4().hex[:10]}"
        with server.connect() as connection:
            connection.execute(
                text(
                    f'CREATE ROLE "{name}" LOGIN '
                    + ("NOINHERIT " if noinherit else "")
                    + "IN ROLE "
                    + ", ".join(member_of)
                )
            )
            connection.execute(
                text(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{name}"')
            )
        created.append(name)
        return _url_for(_superuser_url(), dbname, user=name)

    try:
        yield make
    finally:
        with server.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE usename = ANY(:names)"
                ),
                {"names": created},
            )
            for name in created:
                connection.execute(
                    text(f'REVOKE CONNECT ON DATABASE "{dbname}" FROM "{name}"')
                )
                connection.execute(text(f'DROP ROLE IF EXISTS "{name}"'))
        server.dispose()


def _runtime(url: str) -> DatabaseRuntime:
    return DatabaseRuntime.from_urls(database_url=url)


def test_a_separate_dispatcher_login_in_the_dispatcher_group_boots_and_claims(
    env, login_roles
) -> None:
    runtime = _runtime(login_roles("outbox_dispatcher"))
    try:
        tenant, dispatcher = verify_role_split(
            tenant_factory=env.tenant.session_factory,
            dispatcher_factory=runtime.session_factory,
        )
        assert tenant.name == "app_user" and dispatcher.name.startswith("jr_login_")
        tenant_id = _make_tenant(env.scratch["admin"])
        _arm(env, tenant_id, env.ok)
        runner = JobRunner(
            catalogue=env.catalogue,
            transport=env.transport,
            dispatcher_session_factory=runtime.session_factory,
            tenant_runtime=env.tenant,
            worker_id="runner-login",
            clock=lambda: NOW,
            policy=RelayPolicy(batch_size=1),
        )
        assert runner.drain_once() == 1
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()


def test_a_tenant_login_in_the_dispatcher_group_is_refused(env, login_roles) -> None:
    runtime = _runtime(login_roles("app_user", "outbox_dispatcher"))
    try:
        with pytest.raises(RoleSplitError, match="member of 'outbox_dispatcher'"):
            verify_role_split(
                tenant_factory=runtime.session_factory,
                dispatcher_factory=env.dispatcher.session_factory,
            )
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()


def test_a_tenant_login_in_the_admin_group_is_refused(env, login_roles) -> None:
    runtime = _runtime(login_roles("app_user", "app_admin"))
    try:
        with pytest.raises(RoleSplitError, match="member of 'app_admin'"):
            verify_role_split(
                tenant_factory=runtime.session_factory,
                dispatcher_factory=env.dispatcher.session_factory,
            )
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()


def test_a_dispatcher_login_without_the_typed_claim_grant_is_refused(
    env, login_roles
) -> None:
    runtime = _runtime(login_roles("app_user"))  # connects, but no EXECUTE
    try:
        with pytest.raises(RoleSplitError, match="cannot EXECUTE the typed"):
            verify_role_split(
                tenant_factory=env.tenant.session_factory,
                dispatcher_factory=runtime.session_factory,
            )
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()


def test_an_owning_tenant_role_is_refused(env) -> None:
    owner = _runtime(env.scratch["admin"])  # app_admin owns the tables
    try:
        with pytest.raises(RoleSplitError, match=r"owns \d+ relation"):
            verify_role_split(
                tenant_factory=owner.session_factory,
                dispatcher_factory=env.dispatcher.session_factory,
            )
    finally:
        owner.engine.dispose()
        owner.platform_engine.dispose()


def test_a_failing_audit_in_the_dead_letter_hook_never_reruns_the_handler(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = _make_tenant(env.scratch["admin"])
    _arm(env, tenant_id, env.flaky)
    PROBE.fail = True
    _drain(env)  # attempt 1: waits
    _make_due_again(env)

    def broken_audit(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit down")

    with monkeypatch.context() as broken:
        broken.setattr(job_runs, "audit_dead_letter", broken_audit)
        _drain(env)  # attempt 2 (== max): failed, its record cannot be written

    assert _runs(env, tenant_id, env.flaky) == ["failed"]
    assert _state(env, tenant_id, env.flaky).dead_letter_event_id is None
    with env.tenant.tenant_session(tenant_id) as db:
        (run_id,) = job_runs.unsettled_job_runs(db, tenant_id=tenant_id)
        # Nothing is left for recovery to run again.
        assert recover_expired(db, tenant_id=tenant_id) == ()
        dead = job_runs.settle_job_failure(db, tenant_id=tenant_id, run_id=run_id)
        assert dead is not None and dead.attempts == 2
    with env.tenant.tenant_session(tenant_id) as db:
        assert job_runs.unsettled_job_runs(db, tenant_id=tenant_id) == []
        again = job_runs.settle_job_failure(db, tenant_id=tenant_id, run_id=run_id)
        assert again is None
    assert _state(env, tenant_id, env.flaky).dead_letter_event_id == run_id
    with env.tenant.tenant_session(tenant_id) as db:
        audits = db.scalars(
            select(AuditEvent).where(
                AuditEvent.action == "durable_timers.job.dead_letter"
            )
        ).all()
        assert len(audits) == 1


def test_a_noinherit_membership_in_the_dispatcher_group_is_still_refused(
    env, login_roles
) -> None:
    # USAGE would read false here (nothing is inherited) but the handler could
    # reach the group with SET ROLE; MEMBER refuses it.
    runtime = _runtime(login_roles("app_user", "outbox_dispatcher", noinherit=True))
    try:
        with pytest.raises(RoleSplitError, match="member of 'outbox_dispatcher'"):
            verify_role_split(
                tenant_factory=runtime.session_factory,
                dispatcher_factory=env.dispatcher.session_factory,
            )
    finally:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()
