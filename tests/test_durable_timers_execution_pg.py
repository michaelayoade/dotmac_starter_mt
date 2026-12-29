"""PostgreSQL proofs for the moves of a task run, without processes.

A crash is simulated by stopping between two commits.
"""

from __future__ import annotations

import ast
import inspect
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta

import dotmac_kernel.outbox_event_types as outbox_types_module
import pytest
from dotmac_durable_timers import execution, tasks
from dotmac_durable_timers.execution import (
    STALE,
    CloseWakeUp,
    PushBack,
    RunPolicy,
    Started,
    close_wake_up,
    fail_run,
    finish_run,
    is_retryable,
    lost_run,
    push_wake_up,
    recover_expired,
    renew_runs,
    start_run,
    yield_turn,
)
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.models import TaskRun
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.relay import RelayPolicy, claim_batch_by_type
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from pydantic import BaseModel
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    _tenant_engine,
    _tenant_session,
    scratch,
)

SEND = "tests_tasks:send"
ONCE = "tests_tasks:once"
FREE = "tests_tasks:free"


class Args(BaseModel):
    device_id: str


class Refused(Exception):
    pass


def _spec(code: str, **extra: object) -> TaskSpec:
    extra.setdefault("safe_to_repeat", True)
    extra.setdefault("args_model", Args)
    return TaskSpec(
        code=code,
        handler="tests.unit.task_probe:run",
        **extra,  # type: ignore[arg-type]
    )


def _install(*specs: TaskSpec) -> None:
    outbox_types_module._active_registry = None
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests(
            [
                timers_module,
                ModuleManifest(
                    code="tests_tasks",
                    version="1.0.0",
                    job_package="tests",
                    tasks=specs,
                ),
            ]
        )
    )


@pytest.fixture(autouse=True)
def _vocabulary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox_types_module, "_active_registry", None)
    _install(
        _spec("send", concurrency_key="device:{device_id}", retry_on=(Refused,)),
        _spec("once", safe_to_repeat=False, max_attempts=1),
        _spec("free", max_attempts=2, retry_on=(Refused,)),
    )


class Site:
    def __init__(self, urls: dict[str, str]) -> None:
        self.url = urls["tenant"]
        self.dispatcher = create_engine(urls["dispatcher"])
        self.tenant = _make_tenant(urls["admin"])
        self.admin_url = urls["admin"]
        self.admin = create_engine(urls["admin"])

    def session(self):
        return _tenant_session(self.url, self.tenant)

    def sql(self, statement: str, **values: object) -> None:
        with self.admin.begin() as connection:
            connection.execute(text(statement), values)

    def enqueue(self, task: str = SEND, device: str = "d1", **extra) -> uuid.UUID:
        with self.session() as db:
            run_id = tasks.enqueue_task(
                db,
                tenant_id=self.tenant,
                task=task,
                args=Args(device_id=device),
                **extra,
            )
            db.commit()
        return run_id

    def run(self, run_id: uuid.UUID) -> TaskRun:
        with self.session() as db:
            run = db.get(TaskRun, run_id)
            assert run is not None
            db.expunge(run)
        return run

    def event(self, event_id: uuid.UUID) -> OutboxEvent:
        with self.session() as db:
            event = db.get(OutboxEvent, event_id)
            assert event is not None
            db.expunge(event)
        return event

    def now(self) -> datetime:
        with self.admin.connect() as connection:
            return connection.execute(text("SELECT clock_timestamp()")).scalar_one()

    def start(self, run_id: uuid.UUID, event_id: uuid.UUID | None = None, **extra):
        event_id = event_id or self.run(run_id).wake_event_id
        with self.session() as db:
            outcome = start_run(
                db,
                tenant_id=self.tenant,
                run_id=run_id,
                event_id=event_id or uuid.uuid4(),
                runner="host:1",
                **extra,
            )
            db.commit()
        return outcome

    def started(self, run_id: uuid.UUID) -> Started:
        outcome = self.start(run_id)
        assert isinstance(outcome, Started), outcome
        return outcome

    def move(self, function, **values):
        with self.session() as db:
            outcome = function(db, tenant_id=self.tenant, **values)
            db.commit()
        return outcome

    def finish(self, started: Started, **extra) -> bool:
        return self.move(
            finish_run, run_id=started.run_id, token=started.token, **extra
        )

    def lose(self, started: Started, cause: str = "crash", **extra) -> str:
        return self.move(
            lost_run,
            run_id=started.run_id,
            token=started.token,
            cause=cause,
            **extra,
        )

    def fail(self, started: Started, *, retryable: bool, **extra) -> str:
        return self.move(
            fail_run,
            run_id=started.run_id,
            token=started.token,
            retryable=retryable,
            **{"error_type": "Refused", **extra},
        )

    def expire_lease(self, started: Started) -> None:
        self.sql(
            "UPDATE mod_timers.task_runs "
            "SET lease_until = now() - interval '1 second' WHERE id = :i",
            i=str(started.run_id),
        )

    def make_due(self, run_id: uuid.UUID) -> None:
        """Let a retry wait pass."""
        self.sql(
            "UPDATE mod_timers.task_runs SET due_at = now() WHERE id = :i",
            i=str(run_id),
        )

    def claim(self, lane: str = "default", stale: int = 60, batch: int = 20):
        with Session(self.dispatcher) as db:
            claimed = claim_batch_by_type(
                db,
                worker_id="w",
                policy=RelayPolicy(batch_size=batch, stale_lease_seconds=stale),
                event_types=(tasks.task_event_type(lane),),
            )
            db.commit()
        return claimed


@pytest.fixture
def site(scratch: dict[str, str]) -> Iterator[Site]:  # noqa: F811
    made = Site(scratch)
    yield made
    made.dispatcher.dispose()
    made.admin.dispose()


# ── the start ───────────────────────────────────────────────────────────────


def test_a_start_takes_the_run_and_leases_it_by_the_database_clock(site) -> None:
    run_id = site.enqueue()
    before = site.now()
    started = site.started(run_id)
    run = site.run(run_id)
    assert (run.status, run.attempt, run.runner) == ("running", 1, "host:1")
    assert run.run_token == started.token and run.wake_event_id is None
    assert started.args == {"device_id": "d1"} and started.task == SEND
    assert run.lease_until is not None
    assert timedelta(seconds=89) < run.lease_until - before < timedelta(seconds=95)


def test_the_moves_never_read_the_hosts_clock() -> None:
    """A host an hour wrong changes nothing: no time is taken from it."""
    tree = ast.parse(inspect.getsource(execution))
    called = {
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    }
    assert not {c for c in called if c.startswith(("datetime.", "time.", "date."))}


def test_only_the_awaited_event_can_start_a_run(site) -> None:
    run_id = site.enqueue()
    assert site.start(run_id, uuid.uuid4()) == CloseWakeUp()
    assert site.start(uuid.uuid4(), uuid.uuid4()) == CloseWakeUp()
    assert site.run(run_id).status == "queued"


def test_two_sessions_starting_one_run_start_it_once(site) -> None:
    run_id = site.enqueue()
    event_id = site.run(run_id).wake_event_id
    arguments = {"tenant_id": site.tenant, "run_id": run_id, "event_id": event_id}
    with site.session() as first:
        assert isinstance(start_run(first, runner="a", **arguments), Started)
        second = site.start(run_id, event_id)
        assert isinstance(second, PushBack) and second.reason == "locked"
        first.commit()
    assert site.start(run_id, event_id) == CloseWakeUp()


def test_two_runs_of_one_key_starting_together_start_one(site) -> None:
    first_id, second_id = site.enqueue(), site.enqueue()
    with site.session() as first, ThreadPoolExecutor(1) as pool:
        outcome = start_run(
            first,
            tenant_id=site.tenant,
            run_id=first_id,
            event_id=site.run(first_id).wake_event_id,
            runner="a",
        )
        assert isinstance(outcome, Started)
        other = pool.submit(site.start, second_id)
        time.sleep(0.5)
        assert not other.done()
        first.commit()
        pushed = other.result(timeout=30)
    assert isinstance(pushed, PushBack) and pushed.reason == "key busy"
    assert site.run(second_id).status == "queued"


def test_a_run_past_its_expiry_never_starts(site) -> None:
    run_id = site.enqueue(expires_at=site.now() + timedelta(seconds=1))
    time.sleep(1.1)
    assert site.start(run_id) == CloseWakeUp()
    assert (site.run(run_id).status, site.run(run_id).attempt) == ("expired", 0)


def test_an_early_event_and_a_suspended_tenant_are_pushed_back(site) -> None:
    later = site.now() + timedelta(hours=1)
    early = site.enqueue(run_at=later)
    assert site.start(early) == PushBack(later, "not due")
    run_id = site.enqueue(device="d2")
    site.sql(
        "UPDATE tenants SET suspended_at = now() WHERE id = :i", i=str(site.tenant)
    )
    outcome = site.start(run_id)
    assert isinstance(outcome, PushBack) and outcome.reason == "tenant suspended"
    assert site.run(run_id).status == "queued"


@pytest.mark.parametrize("reason", ["UnknownTask", "ArgumentsNotAccepted"])
def test_what_this_runner_cannot_run_waits_and_is_then_refused(site, reason) -> None:
    run_id = site.enqueue()
    if reason == "UnknownTask":
        _install(_spec("other"))
    else:
        site.sql(
            "UPDATE mod_timers.task_runs SET args = '{}' WHERE id = :i",
            i=str(run_id),
        )
    outcome = site.start(run_id)
    assert isinstance(outcome, PushBack) and outcome.reason == reason
    assert site.run(run_id).status == "queued"
    site.sql(
        "UPDATE mod_timers.task_runs "
        "SET refused_since = now() - interval '16 minutes' WHERE id = :i",
        i=str(run_id),
    )
    assert site.start(run_id) == CloseWakeUp()
    run = site.run(run_id)
    assert (run.status, run.last_error_type) == ("refused", reason)


# ── every row of the crash table ────────────────────────────────────────────


def test_claimed_but_not_started_the_event_claim_expires(site) -> None:
    run_id = site.enqueue()
    (first,) = site.claim()
    assert site.claim() == []
    site.sql(
        "UPDATE outbox_events SET leased_at = now() - interval '61 seconds' "
        "WHERE id = :i",
        i=str(first.id),
    )
    (again,) = site.claim()
    assert again.id == first.id
    assert site.run(run_id).attempt == 0
    assert site.started(run_id).attempt == 1


def test_started_but_the_event_not_closed_it_comes_back_and_closes(site) -> None:
    run_id = site.enqueue()
    (claimed,) = site.claim()
    assert isinstance(site.start(run_id, claimed.id), Started)
    assert site.start(run_id, claimed.id) == CloseWakeUp()
    with Session(site.dispatcher) as db:
        assert execution.close_wake_up(db, event_id=claimed.id, worker_id="w")
        db.commit()
    assert site.event(claimed.id).status == "sent"


@pytest.mark.parametrize("task", [SEND, ONCE])
def test_started_but_never_handed_to_the_child_it_is_given_back(site, task) -> None:
    started = site.started(site.enqueue(task))
    assert site.lose(started, "interrupted", never_handed=True) == "waiting"
    run = site.run(started.run_id)
    assert (run.attempt, run.crash_count, run.run_token) == (0, 0, None)
    assert site.started(started.run_id).attempt == 1


def test_a_dead_runner_is_repaired_by_the_lease(site) -> None:
    started = site.started(site.enqueue())
    assert site.move(recover_expired) == ()
    site.expire_lease(started)
    assert site.move(recover_expired) == ((started.run_id, "waiting"),)
    run = site.run(started.run_id)
    assert (run.attempt, run.crash_count, run.last_error_type) == (0, 1, None)


def test_a_child_lost_mid_handler_leaves_no_effects(site) -> None:
    started = site.started(site.enqueue())
    with site.session() as child:
        effect = tasks.enqueue_task(
            child, tenant_id=site.tenant, task=FREE, args={"device_id": "e"}
        )
        child.rollback()
    assert site.lose(started) == "waiting"
    with site.session() as db:
        assert db.get(TaskRun, effect) is None
    run = site.run(started.run_id)
    assert run.wake_event_id is not None
    assert site.event(run.wake_event_id).available_at == run.due_at
    assert run.due_at > site.now() + timedelta(seconds=25)


def test_a_commit_whose_answer_was_lost_is_read_from_the_row(site) -> None:
    started = site.started(site.enqueue())
    assert site.finish(started, result={"sent": 1}) is True
    assert site.lose(started) == STALE
    assert site.fail(started, retryable=True) == STALE
    run = site.run(started.run_id)
    assert (run.status, run.result, run.crash_count) == ("succeeded", {"sent": 1}, 0)
    assert run.finished_at is not None and run.lease_until is None


def test_an_old_child_finishing_after_a_takeover_matches_nothing(site) -> None:
    old = site.started(site.enqueue())
    site.expire_lease(old)
    site.move(recover_expired)
    site.make_due(old.run_id)
    new = site.started(old.run_id)
    assert new.token != old.token
    assert site.finish(old) is False
    assert site.lose(old) == STALE
    assert site.move(renew_runs, tokens=[old.token]).lost == {old.token}
    assert site.run(old.run_id).status == "running"
    assert site.finish(new) is True


# ── counters and ends ───────────────────────────────────────────────────────


def test_an_interruption_costs_neither_an_attempt_nor_a_crash(site) -> None:
    started = site.started(site.enqueue())
    assert site.lose(started, "interrupted") == "waiting"
    run = site.run(started.run_id)
    assert (run.attempt, run.crash_count) == (0, 0)
    assert run.due_at <= site.now()


def test_the_third_crash_fails_the_run(site) -> None:
    run_id = site.enqueue()
    for expected in ("waiting", "waiting", "failed"):
        site.make_due(run_id)
        assert site.lose(site.started(run_id)) == expected
    run = site.run(run_id)
    assert (run.crash_count, run.attempt, run.last_error_type) == (3, 0, "CrashLimit")


@pytest.mark.parametrize("how", ["reported", "expired", "cancel asked"])
def test_a_lost_unrepeatable_run_fails_and_does_not_repeat(site, how) -> None:
    run_id = site.enqueue(ONCE)
    event_id = site.run(run_id).wake_event_id
    started = site.started(run_id)
    if how == "cancel asked":
        site.move(tasks.cancel_run, run_id=run_id)
    if how == "expired":
        site.expire_lease(started)
        assert site.move(recover_expired) == ((run_id, "failed"),)
    else:
        assert site.lose(started, "interrupted") == "failed"
    run = site.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", "OutcomeUnknown")
    assert run.wake_event_id is None
    assert site.start(run_id, event_id) == CloseWakeUp()


def test_retries_stop_at_the_declared_attempts(site) -> None:
    run_id = site.enqueue(FREE)
    first = site.started(run_id)
    assert site.fail(first, retryable=True) == "waiting"
    run = site.run(run_id)
    assert (run.attempt, run.last_error_type) == (1, "Refused")
    assert timedelta(seconds=25) < run.due_at - site.now() < timedelta(seconds=37)
    site.make_due(run_id)
    assert site.fail(site.started(run_id), retryable=True) == "failed"
    assert site.run(run_id).attempt == 2


def test_an_error_not_worth_retrying_fails_at_once(site) -> None:
    started = site.started(site.enqueue())
    assert site.fail(started, retryable=False) == "failed"


def test_what_is_retried() -> None:
    send = _spec("x", retry_on=(Refused,))
    once = _spec("y", safe_to_repeat=False, max_attempts=1)

    class Orig(Exception):
        def __init__(self, sqlstate: str | None) -> None:
            self.sqlstate = sqlstate

    def error(state: str | None, kind=DBAPIError):
        return kind("select 1", {}, Orig(state))

    assert is_retryable(send, Refused())
    assert not is_retryable(send, ValueError())
    for state in ("40001", "40P01", "55P03", "57P01", "08006"):
        assert is_retryable(send, error(state))
        assert not is_retryable(once, error(state))
    assert is_retryable(send, error(None, OperationalError))
    assert not is_retryable(send, error("23505"))
    # A command says "busy" to a person; the run is still tried again.
    busy = ConflictError("Busy.", code="busy")
    busy.__cause__ = error("55P03", OperationalError)
    assert is_retryable(send, busy)
    assert not is_retryable(once, busy)
    assert not is_retryable(send, ConflictError("No.", code="wrong_state"))


def test_a_result_that_cannot_be_stored_is_refused(site) -> None:
    started = site.started(site.enqueue())
    for result in (object(), float("nan"), "x" * 20_000, "a\x00b"):
        with pytest.raises(tasks.TaskError):
            site.finish(started, result=result)
    assert site.run(started.run_id).status == "running"


# ── cancel against finish ───────────────────────────────────────────────────


def test_a_finish_waits_for_a_cancel_and_still_succeeds(site) -> None:
    started = site.started(site.enqueue())
    with site.session() as canceller, ThreadPoolExecutor(1) as pool:
        tasks.cancel_run(canceller, tenant_id=site.tenant, run_id=started.run_id)
        finishing = pool.submit(site.finish, started)
        time.sleep(0.5)
        assert not finishing.done()
        canceller.commit()
        assert finishing.result(timeout=30) is True
    assert site.run(started.run_id).status == "succeeded"


def test_a_stopped_repeatable_run_ends_cancelled(site) -> None:
    started = site.started(site.enqueue())
    site.move(tasks.cancel_run, run_id=started.run_id)
    assert site.fail(started, retryable=True) == "cancelled"
    assert site.run(started.run_id).finished_at is not None


def test_a_cancel_after_the_finish_finds_it_done(site) -> None:
    started = site.started(site.enqueue())

    def cancel() -> str:
        return site.move(tasks.cancel_run, run_id=started.run_id)

    with site.session() as child, ThreadPoolExecutor(1) as pool:
        assert finish_run(
            child,
            tenant_id=site.tenant,
            run_id=started.run_id,
            token=started.token,
        )
        cancelling = pool.submit(cancel)
        time.sleep(0.5)
        assert not cancelling.done()
        child.commit()
        assert cancelling.result(timeout=30) == tasks.CANCEL_NOT_ACTIVE
    assert site.run(started.run_id).status == "succeeded"


# ── leases ──────────────────────────────────────────────────────────────────


def test_renewal_reports_stops_and_losses_and_skips_a_locked_row(site) -> None:
    one = site.started(site.enqueue(FREE))
    two = site.started(site.enqueue(FREE, "d2"))
    gone = uuid.uuid4()
    site.move(tasks.cancel_run, run_id=two.run_id)
    before = site.run(one.run_id).lease_until
    assert before is not None
    renewal = site.move(renew_runs, tokens=[one.token, two.token, gone])
    assert renewal.renewed == {one.token, two.token}
    assert (renewal.stop, renewal.lost) == ({two.token}, {gone})
    assert site.run(one.run_id).lease_until > before

    with site.session() as holder:
        holder.execute(
            select(TaskRun).where(TaskRun.id == one.run_id).with_for_update()
        ).all()
        skipped = site.move(renew_runs, tokens=[one.token, two.token])
    assert skipped.renewed == {two.token}
    assert skipped.held == {one.token, two.token} and skipped.lost == frozenset()


def test_recovery_skips_a_locked_row_and_an_unknown_task_waits(site) -> None:
    started = site.started(site.enqueue())
    site.expire_lease(started)
    with site.session() as holder:
        holder.execute(
            select(TaskRun).where(TaskRun.id == started.run_id).with_for_update()
        ).all()
        assert site.move(recover_expired) == ()
    _install(_spec("other"))
    assert site.move(recover_expired) == ()
    site.sql(
        "UPDATE mod_timers.task_runs SET lease_until = now() - interval '25 hours' "
        "WHERE id = :i",
        i=str(started.run_id),
    )
    assert site.move(recover_expired) == ((started.run_id, "failed"),)
    assert site.run(started.run_id).last_error_type == "OutcomeUnknown"


# ── the concurrency key ─────────────────────────────────────────────────────


def test_a_busy_key_pushes_back_and_its_release_wakes_exactly_one(site) -> None:
    first, second, third = (site.enqueue() for _ in range(3))
    events = {e.id: e for e in site.claim()}
    assert len(events) == 3
    started = None
    for run_id in (first, second, third):
        event_id = site.run(run_id).wake_event_id
        outcome = site.start(run_id, event_id)
        with Session(site.dispatcher) as db:
            if isinstance(outcome, Started):
                started = outcome
                execution.close_wake_up(db, event_id=event_id, worker_id="w")
            else:
                assert outcome.reason == "key busy"
                assert execution.push_wake_up(
                    db, event_id=event_id, worker_id="w", until=outcome.until
                )
            db.commit()
    assert started is not None and started.run_id == first
    assert site.claim() == []
    assert site.finish(started) is True
    (woken,) = site.claim()
    assert woken.id == site.run(second).wake_event_id
    assert woken.attempts == 0
    assert site.event(site.run(third).wake_event_id).available_at > site.now()


def test_a_release_leaves_a_run_still_waiting_out_its_retry(site) -> None:
    first, second = site.enqueue(), site.enqueue()
    assert site.fail(site.started(first), retryable=True) == "waiting"
    waiting = site.run(first).wake_event_id
    started = site.started(second)
    site.finish(started)
    assert site.event(waiting).available_at > site.now() + timedelta(seconds=25)


def test_a_policy_that_makes_no_sense_is_refused() -> None:
    for values in ({"lease_seconds": 0}, {"crash_limit": -1}, {"jitter": -0.1}):
        with pytest.raises(tasks.TaskError):
            RunPolicy(**values)


def test_the_dispatcher_cannot_make_a_move(site) -> None:
    with Session(site.dispatcher) as db, pytest.raises(DBAPIError, match="denied"):
        db.execute(update(TaskRun).values(lease_until=func.now()))


# ── review fixes, 2026-12-22 ────────────────────────────────────────────────


def test_a_cancel_of_work_that_may_have_happened_never_says_cancelled(site) -> None:
    started = site.started(site.enqueue(ONCE))
    site.move(tasks.cancel_run, run_id=started.run_id)
    assert site.fail(started, retryable=False) == "failed"
    run = site.run(started.run_id)
    assert (run.status, run.last_error_type) == ("failed", "OutcomeUnknown")
    with site.session() as db:
        view = tasks.get_run(db, tenant_id=site.tenant, run_id=started.run_id)
    assert view is not None and "may already have happened" in str(view.note)


def test_a_cancel_after_the_handler_returned_is_too_late(site) -> None:
    started = site.started(site.enqueue(ONCE))
    site.move(tasks.cancel_run, run_id=started.run_id)
    assert site.finish(started) is True
    run = site.run(started.run_id)
    assert run.status == "succeeded" and run.cancel_requested_at is not None
    with site.session() as db:
        view = tasks.get_run(db, tenant_id=site.tenant, run_id=started.run_id)
    assert view is not None and "stop was asked" in str(view.note)


def test_the_wait_for_a_runner_that_knows_the_task_counts_from_the_refusal(
    site,
) -> None:
    run_id = site.enqueue()
    site.sql(
        "UPDATE mod_timers.task_runs SET due_at = now() - interval '25 hours' "
        "WHERE id = :i",
        i=str(run_id),
    )
    _install(_spec("other", safe_to_repeat=True))
    outcome = site.start(run_id)
    assert isinstance(outcome, PushBack) and outcome.reason == "UnknownTask"
    first = site.run(run_id).refused_since
    assert first is not None
    assert isinstance(site.start(run_id), PushBack)
    assert site.run(run_id).refused_since == first
    _install(_spec("send", safe_to_repeat=True))
    site.started(run_id)
    assert site.run(run_id).refused_since is None


@pytest.mark.parametrize("already", [False, True])
def test_a_request_without_expiry_is_not_lost_in_a_run_that_expires(
    site, already: bool
) -> None:
    run_id = site.enqueue(dedupe_key="k", expires_at=site.now() + timedelta(seconds=1))
    if already:
        time.sleep(1.1)
    assert site.enqueue(dedupe_key="k") == run_id
    time.sleep(0 if already else 1.1)
    assert site.run(run_id).expires_at is None
    assert site.started(run_id).run_id == run_id


def test_joining_keeps_the_later_expiry(site) -> None:
    soon, late = site.now() + timedelta(hours=1), site.now() + timedelta(hours=2)
    run_id = site.enqueue(dedupe_key="k", expires_at=soon)
    site.enqueue(dedupe_key="k", expires_at=late)
    assert site.run(run_id).expires_at == late
    site.enqueue(dedupe_key="k", expires_at=soon)
    assert site.run(run_id).expires_at == late


def test_releasing_a_key_never_pushes_a_waiting_run_back(site) -> None:
    holder, oldest = site.enqueue(), site.enqueue()
    started = site.started(holder)
    event_id = site.run(oldest).wake_event_id
    site.sql(
        "UPDATE outbox_events SET available_at = now() - interval '10 minutes' "
        "WHERE id = :i",
        i=str(event_id),
    )
    before = site.event(event_id).available_at
    site.finish(started)
    assert site.event(event_id).available_at == before


@pytest.mark.parametrize("scope", ["another", "none"])
def test_a_session_of_the_wrong_organisation_fails_loudly(site, scope: str) -> None:
    run_id = site.enqueue()
    (claimed,) = site.claim()
    held = site.started(site.enqueue(FREE, "d2"))
    other = _make_tenant(site.admin_url)

    @contextmanager
    def wrong():
        if scope == "another":
            with _tenant_session(site.url, other) as db:
                yield db
        else:
            engine = create_engine(site.url)
            with Session(engine) as db:
                yield db
            engine.dispose()

    of_tenant = {"tenant_id": site.tenant}
    of_run = {**of_tenant, "run_id": held.run_id, "token": held.token}
    moves = (
        lambda db: start_run(
            db, run_id=run_id, event_id=claimed.id, runner="r", **of_tenant
        ),
        lambda db: finish_run(db, **of_run),
        lambda db: fail_run(db, error_type="E", retryable=False, **of_run),
        lambda db: lost_run(db, cause="crash", **of_run),
        lambda db: renew_runs(db, tokens=[held.token], **of_tenant),
        lambda db: recover_expired(db, **of_tenant),
        lambda db: execution.wake_next_for_key(
            db, concurrency_key="device:d1", **of_tenant
        ),
    )
    for move in moves:
        with wrong() as db, pytest.raises(tasks.TaskError, match="organisation"):
            move(db)
    assert site.event(claimed.id).status == "claimed"
    assert site.run(run_id).status == "queued"
    assert site.run(held.run_id).status == "running"


def test_renewal_looks_only_at_running_runs(site) -> None:
    started = site.started(site.enqueue())
    seen: list[str] = []
    with site.session() as db:

        def capture(conn, cursor, statement, *rest) -> None:
            if "task_runs" in statement:
                seen.append(statement)

        event.listen(db.get_bind(), "before_cursor_execute", capture)
        renew_runs(db, tenant_id=site.tenant, tokens=[started.token, uuid.uuid4()])
        event.remove(db.get_bind(), "before_cursor_execute", capture)
        db.commit()
    assert len(seen) == 2
    assert all("task_runs.status =" in statement for statement in seen), seen


@pytest.mark.parametrize("error", ["TimeLimit", "TimeoutError"])
def test_a_failed_run_that_may_not_be_repeated_warns_staff(site, error: str) -> None:
    once, free = (
        site.started(site.enqueue(ONCE, "a")),
        site.started(site.enqueue(FREE, "b")),
    )
    for started in (once, free):
        site.fail(started, error_type=error, retryable=False)
    with site.session() as db:
        listed = tasks.list_unknown_outcomes(db, tenant_id=site.tenant)
        plain = tasks.get_run(db, tenant_id=site.tenant, run_id=free.run_id)
    assert [view.id for view in listed] == [once.run_id]
    assert listed[0].last_error_type == error
    assert "may already have happened" in str(listed[0].note)
    assert plain is not None and plain.note is None


@pytest.mark.parametrize("then", ["key busy", "suspended"])
def test_a_refusal_is_forgotten_once_a_runner_accepts_or_the_tenant_stops(
    site, then: str
) -> None:
    holder, run_id = site.enqueue(), site.enqueue()
    _install(_spec("other"))
    assert site.start(run_id).reason == "UnknownTask"
    assert site.run(run_id).refused_since is not None
    if then == "suspended":
        site.sql(
            "UPDATE tenants SET suspended_at = now() WHERE id = :i",
            i=str(site.tenant),
        )
    else:
        _install(_spec("send", concurrency_key="device:{device_id}"))
        site.started(holder)
    outcome = site.start(run_id)
    assert isinstance(outcome, PushBack)
    assert site.run(run_id).refused_since is None


LANES = RunPolicy(lane_priority={"urgent": 10, "default": 5, "bulk": 0})


def _lane_event(site, lane: str):
    (claimed,) = site.claim(lane)
    return claimed


@pytest.mark.parametrize(
    ("first", "second", "ends_in"),
    [("urgent", "bulk", "urgent"), ("bulk", "urgent", "urgent")],
)
def test_a_joined_request_can_raise_a_run_s_lane_and_never_lower_it(
    site, first: str, second: str, ends_in: str
) -> None:
    run_id = site.enqueue(dedupe_key="k", lane=first)
    assert site.enqueue(dedupe_key="k", lane=second) == run_id
    assert site.run(run_id).lane == first
    claimed = _lane_event(site, second)
    outcome = site.start(run_id, claimed.id, event_lane=second, policy=LANES)
    assert site.run(run_id).lane == ends_in
    if second == "urgent":
        assert isinstance(outcome, Started) and outcome.lane == "urgent"
    else:
        assert outcome == CloseWakeUp()
        started = site.start(run_id, event_lane=first, policy=LANES)
        assert isinstance(started, Started) and started.lane == "urgent"


def test_a_raised_run_keeps_its_place_while_its_key_is_busy(site) -> None:
    site.started(site.enqueue())
    run_id = site.enqueue(dedupe_key="k", lane="bulk")
    site.enqueue(dedupe_key="k", lane="urgent")
    claimed = _lane_event(site, "urgent")
    outcome = site.start(run_id, claimed.id, event_lane="urgent", policy=LANES)
    assert isinstance(outcome, PushBack)
    run = site.run(run_id)
    assert (run.lane, run.wake_event_id) == ("urgent", claimed.id)


@pytest.mark.parametrize("how", ["closed", "gone"])
def test_a_higher_lane_run_without_a_wake_up_holds_nobody_back(site, how: str) -> None:
    broken = site.enqueue(lane="urgent")
    run_id = site.enqueue(lane="bulk")
    assert site.start(run_id, policy=LANES).reason == "outranked"
    event_id = str(site.run(broken).wake_event_id)
    if how == "closed":
        site.sql("UPDATE outbox_events SET status = 'sent' WHERE id = :i", i=event_id)
    else:
        site.sql("DELETE FROM outbox_events WHERE id = :i", i=event_id)
    assert isinstance(site.start(run_id, policy=LANES), Started)


def test_a_run_far_back_in_a_busy_key_asks_again_later(site: Site) -> None:
    holder, *waiting = (site.enqueue(SEND, "d9") for _ in range(5))
    site.started(holder)
    policy = RunPolicy(busy_retry_seconds=10, busy_retry_max_seconds=25, jitter=0)

    def wait_of(run_id: uuid.UUID) -> float:
        outcome = site.start(run_id, policy=policy)
        assert isinstance(outcome, PushBack), outcome
        return (outcome.until - site.now()).total_seconds()

    assert 8 < wait_of(waiting[0]) <= 10
    assert 18 < wait_of(waiting[1]) <= 20
    assert 23 < wait_of(waiting[3]) <= 25  # capped


def test_unknown_tasks_do_not_stand_in_front_of_known_expired_runs(
    site: Site,
) -> None:
    unknown = [site.enqueue(SEND, f"u{n}") for n in range(3)]
    known = site.enqueue(SEND, "k1")
    for run_id in (*unknown, known):
        site.started(run_id)
    site.sql(
        "UPDATE mod_timers.task_runs SET task_code = 'gone' WHERE id = ANY(:ids)",
        ids=unknown,
    )
    site.sql(
        "UPDATE mod_timers.task_runs SET lease_until = now() - interval '1 hour' "
        "+ (CASE WHEN id = :known THEN interval '1 minute' ELSE '0' END)",
        known=known,
    )
    outcomes = site.move(recover_expired, limit=2)
    assert [run_id for run_id, _ in outcomes] == [known]


# ── changing places, with several runners ───────────────────────────────────


def _older(site, run_id: uuid.UUID) -> None:
    site.sql(
        "UPDATE mod_timers.task_runs SET due_at = due_at - interval '1 hour' "
        "WHERE id = :i",
        i=str(run_id),
    )


def test_a_wake_up_changing_places_cannot_be_claimed_meanwhile(
    site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The forced order that lost a run: a second runner claims the older run's
    wake-up between the first one choosing it and writing."""
    new = site.enqueue(FREE)
    old = site.enqueue(FREE)
    _older(site, old)
    (mine,) = site.claim(batch=1)
    assert mine.id == site.run(new).wake_event_id
    theirs: list = []
    real = execution._change_places

    def paused(*args):
        theirs.extend(site.claim())
        return real(*args)

    monkeypatch.setattr(execution, "_change_places", paused)
    outcome = site.start(new, mine.id, oldest_first=True)
    assert isinstance(outcome, Started) and outcome.run_id == old
    # What the second runner would then do with whatever it got.
    for wake in theirs:
        if site.start(uuid.UUID(wake.payload["run_id"]), wake.id) == CloseWakeUp():
            site.sql(
                "UPDATE outbox_events SET status = 'sent' WHERE id = :i",
                i=str(wake.id),
            )
    left = site.run(new)
    assert left.status == "queued"
    assert site.event(left.wake_event_id).status in ("pending", "processing")
    assert theirs == []


@pytest.mark.parametrize("runners", [2, 4])
def test_many_starts_at_once_deadlock_nobody_and_lose_no_run(
    site, runners: int
) -> None:
    total = 800
    with site.session() as db:
        ids = [
            tasks.enqueue_task(
                db, tenant_id=site.tenant, task=FREE, args=Args(device_id=str(n))
            )
            for n in range(total)
        ]
        db.commit()
    for n, run_id in enumerate(ids[::-1][:200]):
        # Later requests that are due earlier, so that places change often.
        site.sql(
            "UPDATE mod_timers.task_runs "
            "SET due_at = due_at - make_interval(mins => :m) WHERE id = :i",
            m=n + 1,
            i=str(run_id),
        )
    started: list[uuid.UUID] = []
    errors: list[str] = []
    deadline = time.monotonic() + 600

    def work(number: int) -> None:
        engine = _tenant_engine(site.url, site.tenant)
        name = f"host:{number}"
        try:
            while len(started) < total and time.monotonic() < deadline:
                with Session(site.dispatcher) as db, db.begin():
                    claimed = claim_batch_by_type(
                        db,
                        worker_id=name,
                        policy=RelayPolicy(batch_size=5),
                        event_types=(tasks.task_event_type("default"),),
                    )
                for event in claimed:
                    try:
                        with Session(engine) as db, db.begin():
                            outcome = start_run(
                                db,
                                tenant_id=site.tenant,
                                run_id=uuid.UUID(event.payload["run_id"]),
                                event_id=event.id,
                                runner=name,
                                oldest_first=True,
                            )
                            if isinstance(outcome, Started):
                                yield_turn(db, tenant_id=site.tenant)
                    except OperationalError as exc:
                        errors.append(str(exc.orig).splitlines()[0])
                        continue
                    if isinstance(outcome, Started):
                        started.append(outcome.run_id)
                    with Session(site.dispatcher) as db, db.begin():
                        if isinstance(outcome, PushBack):
                            push_wake_up(
                                db,
                                event_id=event.id,
                                worker_id=name,
                                until=outcome.until,
                            )
                        else:
                            close_wake_up(db, event_id=event.id, worker_id=name)
        finally:
            engine.dispose()

    threads = [threading.Thread(target=work, args=(n,)) for n in range(runners)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(started) == total and set(started) == set(ids)
