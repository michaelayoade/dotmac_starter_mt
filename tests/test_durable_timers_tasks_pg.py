"""PostgreSQL proofs for queueing, reading and cancelling task runs."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import dotmac_kernel.outbox_event_types as outbox_types_module
import pytest
from dotmac_durable_timers import tasks
from dotmac_durable_timers.builtin import purge_finished_runs
from dotmac_durable_timers.jobs import JobRunContext
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.models import TaskRun
from dotmac_kernel.audit_record import set_audit_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.relay import RelayPolicy, claim_batch_by_type
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    _tenant_session,
    scratch,
)

TASK = "tests_tasks:send"


class Args(BaseModel):
    device_id: str
    note: str = ""
    weight: float = 0.0


class Aliased(BaseModel):
    device_id: str = Field(alias="deviceId")


@pytest.fixture(autouse=True)
def _vocabulary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox_types_module, "_active_registry", None)
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests(
            [
                timers_module,
                ModuleManifest(
                    code="tests_tasks",
                    version="1.0.0",
                    job_package="tests",
                    tasks=(
                        TaskSpec(
                            code="send",
                            handler="tests.unit.task_probe:run",
                            args_model=Args,
                            lane="bulk",
                            concurrency_key="device:{device_id}",
                            safe_to_repeat=True,
                        ),
                        TaskSpec(
                            code="aliased",
                            handler="tests.unit.task_probe:run",
                            args_model=Aliased,
                            safe_to_repeat=True,
                        ),
                    ),
                ),
            ]
        )
    )


@pytest.fixture
def site(scratch: dict[str, str]) -> Iterator[tuple[str, uuid.UUID, str]]:  # noqa: F811
    yield scratch["tenant"], _make_tenant(scratch["admin"]), scratch["admin"]


def _enqueue(db: Session, tenant_id: uuid.UUID, **kwargs: object) -> uuid.UUID:
    kwargs.setdefault("args", Args(device_id="d1"))
    return tasks.enqueue_task(db, tenant_id=tenant_id, task=TASK, **kwargs)  # type: ignore[arg-type]


def _count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def test_who_asked_is_the_person_of_the_session(site) -> None:
    url, tenant, _ = site
    person = uuid.uuid4()
    with _tenant_session(url, tenant) as db:
        nobody = _enqueue(db, tenant)
        set_audit_person(db, person_id=person, name="x", tenant_id=tenant)
        asked = _enqueue(db, tenant)
        assert db.get(TaskRun, nobody).requested_by is None
        assert db.get(TaskRun, asked).requested_by == str(person)


def test_a_rolled_back_caller_leaves_no_run_and_no_event(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        _enqueue(db, tenant)
        assert (_count(db, TaskRun), _count(db, OutboxEvent)) == (1, 1)
        db.rollback()
        assert (_count(db, TaskRun), _count(db, OutboxEvent)) == (0, 0)


def test_the_run_and_its_wake_up_are_written_together(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        later = _db_now(db) + timedelta(hours=1)
        run_id = _enqueue(db, tenant, run_at=later)
        db.commit()
        run = db.get(TaskRun, run_id)
        assert run is not None and run.concurrency_key == "device:d1"
        event = db.get(OutboxEvent, run.wake_event_id)
        assert event is not None
        assert event.event_type == "durable_timers.task_due.bulk.v1"
        assert event.available_at == later
        assert event.payload == {"run_id": str(run_id), "step_no": 0}
        view = tasks.get_run(db, tenant_id=tenant, run_id=run_id)
        assert view is not None
        assert (view.task, view.status, view.arg_names) == (
            TASK,
            "queued",
            ("device_id", "note", "weight"),
        )


def _start(db: Session, run_id: uuid.UUID) -> None:
    """What a runner's start writes."""
    db.execute(
        update(TaskRun)
        .where(TaskRun.id == run_id)
        .values(
            status="running",
            run_token=uuid.uuid4(),
            lease_until=func.now() + text("interval '90 seconds'"),
            wake_event_id=None,
        )
    )


def _db_now(db: Session) -> datetime:
    return db.execute(select(func.now())).scalar_one()


def test_a_duplicate_key_joins_the_run_that_has_not_started(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        first = _enqueue(db, tenant, dedupe_key="k")
        assert _enqueue(db, tenant, dedupe_key="k") == first
        db.commit()
        assert _enqueue(db, tenant, dedupe_key="k") == first
        assert (_count(db, TaskRun), _count(db, OutboxEvent)) == (1, 1)


@pytest.mark.parametrize("cancel_asked", [False, True])
def test_a_key_never_joins_a_started_run(site, cancel_asked: bool) -> None:
    """A running run has read the old data, and may be about to stop."""
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        first = _enqueue(db, tenant, dedupe_key="k")
        _start(db, first)
        if cancel_asked:
            tasks.cancel_run(db, tenant_id=tenant, run_id=first)
        second = _enqueue(db, tenant, dedupe_key="k")
        assert second != first
        # One running, one waiting to start: further requests join the latter.
        assert _enqueue(db, tenant, dedupe_key="k") == second


def test_a_retrying_run_and_a_new_queued_run_share_a_key(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        first = _enqueue(db, tenant, dedupe_key="k")
        db.execute(update(TaskRun).values(status="waiting", wake_event_id=None))
        assert _enqueue(db, tenant, dedupe_key="k") != first
        db.commit()


def test_an_earlier_request_brings_the_queued_run_forward(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        week = _db_now(db) + timedelta(days=7)
        run_id = _enqueue(db, tenant, dedupe_key="k", run_at=week)
        db.commit()
        assert _enqueue(db, tenant, dedupe_key="k") == run_id
        now = _db_now(db)
        run = db.get(TaskRun, run_id)
        assert run is not None and run.due_at == now
        event = db.get(OutboxEvent, run.wake_event_id)
        assert event is not None
        db.refresh(event)
        assert event.available_at == now
        # A later request leaves it where it is.
        assert _enqueue(db, tenant, dedupe_key="k", run_at=week) == run_id
        db.refresh(run)
        assert run.due_at == now


def test_different_arguments_under_one_key_are_refused(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        _enqueue(db, tenant, dedupe_key="k")
        with pytest.raises(tasks.TaskError, match="different arguments") as refused:
            _enqueue(
                db, tenant, dedupe_key="k", args=Args(device_id="d1", note="SECRET")
            )
        assert "SECRET" not in str(refused.value)


def test_a_joined_run_cannot_start_until_every_joiner_commits(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        run_id = _enqueue(db, tenant, dedupe_key="k")
        db.commit()
    start = select(TaskRun.id).where(TaskRun.id == run_id)
    with _tenant_session(url, tenant) as one, _tenant_session(url, tenant) as two:
        assert _enqueue(one, tenant, dedupe_key="k") == run_id
        # A second joiner is not blocked by the first.
        two.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert _enqueue(two, tenant, dedupe_key="k") == run_id
        with _tenant_session(url, tenant) as runner:
            assert runner.scalar(start.with_for_update(skip_locked=True)) is None
            one.commit()
            assert runner.scalar(start.with_for_update(skip_locked=True)) is None
            two.commit()
            assert runner.scalar(start.with_for_update(skip_locked=True)) == run_id


def test_a_run_that_started_before_the_join_is_not_joined(site) -> None:
    """The start commits while the joiner waits on its lock."""
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        first = _enqueue(db, tenant, dedupe_key="k")
        db.commit()
    with _tenant_session(url, tenant) as runner, ThreadPoolExecutor(1) as pool:
        _start(runner, first)

        def join() -> uuid.UUID:
            with _tenant_session(url, tenant) as db:
                run_id = _enqueue(db, tenant, dedupe_key="k")
                db.commit()
                return run_id

        waiting = pool.submit(join)
        time.sleep(0.5)
        assert not waiting.done()
        runner.commit()
        assert waiting.result(timeout=10) != first


def test_a_winner_that_finishes_in_the_gap_leaves_no_error(
    site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The insert collides, then the other run starts before the second look."""
    url, tenant, _ = site
    with _tenant_session(url, tenant) as other:
        first = _enqueue(other, tenant, dedupe_key="k")
        other.commit()
        join = tasks._join_queued
        calls: list[int] = []

        def missed(db: Session, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return None  # looked before the winner committed
            _start(other, first)
            other.commit()
            return join(db, **kwargs)

        monkeypatch.setattr(tasks, "_join_queued", missed)
        with _tenant_session(url, tenant) as db:
            second = _enqueue(db, tenant, dedupe_key="k")
            db.commit()
    assert second != first and len(calls) == 2


def test_the_callers_own_error_is_not_taken_for_a_duplicate(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        _enqueue(db, tenant, dedupe_key="k")
        db.commit()
        db.add(OutboxEvent(tenant_id=tenant, event_type=None, status="pending"))
        with pytest.raises(IntegrityError, match="event_type"):
            _enqueue(db, tenant, dedupe_key="k")


def test_another_tenant_sees_and_cancels_nothing(site) -> None:
    url, tenant, admin = site
    other = _make_tenant(admin)
    with _tenant_session(url, tenant) as db:
        run_id = _enqueue(db, tenant)
        db.commit()
    with _tenant_session(url, other) as db:
        assert _count(db, TaskRun) == 0
        assert tasks.get_run(db, tenant_id=tenant, run_id=run_id) is None
        assert tasks.list_runs(db, tenant_id=tenant) == ()
        assert tasks.cancel_run(db, tenant_id=tenant, run_id=run_id) == "not_found"
        with pytest.raises(DBAPIError, match="row-level security"):
            _enqueue(db, tenant)


def test_cancel_ends_a_waiting_run_and_only_asks_a_running_one(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        queued = _enqueue(db, tenant)
        running = _enqueue(db, tenant)
        _start(db, running)
        assert tasks.cancel_run(db, tenant_id=tenant, run_id=queued) == "cancelled"
        assert tasks.cancel_run(db, tenant_id=tenant, run_id=queued) == "not_active"
        assert tasks.cancel_run(db, tenant_id=tenant, run_id=running) == "requested"
        view = tasks.get_run(db, tenant_id=tenant, run_id=running)
        assert view is not None and view.status == "running"
        assert view.cancel_requested_at is not None
        assert [r.id for r in tasks.list_runs(db, tenant_id=tenant)] != []
        assert [
            r.id for r in tasks.list_runs(db, tenant_id=tenant, status="cancelled")
        ] == [queued]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"args": {"device_id": 5, "note": "SECRET-value"}}, "device_id"),
        ({"args": {"device_id": "d", "note": "x" * 17000}}, "exceed"),
        ({"run_at": datetime(2029, 1, 3)}, "timezone-aware"),
        ({"expires_at": datetime(2020, 1, 1, tzinfo=UTC)}, "after the run is due"),
        ({"dedupe_key": "k" * 201}, "dedupe_key"),
        ({"dedupe_key": "SECRET\x00"}, "dedupe_key"),
        ({"correlation_id": "c" * 201}, "correlation_id"),
        ({"args": {"device_id": "d", "note": "SECRET\x00"}}, "NUL"),
        ({"args": {"device_id": "d", "weight": float("nan")}}, "stored|read back"),
        ({"args": {"device_id": "d", "note": "SECRET\ud800"}}, "stored|accepted"),
    ],
)
def test_a_refused_request_writes_nothing(site, kwargs, message: str) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        with pytest.raises(tasks.TaskError, match=message) as refused:
            _enqueue(db, tenant, **kwargs)
        assert "SECRET" not in str(refused.value)
        assert (_count(db, TaskRun), _count(db, OutboxEvent)) == (0, 0)


def test_arguments_that_would_not_read_back_are_refused(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        with pytest.raises(tasks.TaskError, match="read back"):
            tasks.enqueue_task(
                db,
                tenant_id=tenant,
                task="tests_tasks:aliased",
                args={"deviceId": "d1"},
            )
        assert _count(db, TaskRun) == 0


def test_the_database_clock_times_a_run(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        run_id = _enqueue(db, tenant)
        run = db.get(TaskRun, run_id)
        assert run is not None
        assert run.queued_at == run.due_at == _db_now(db)


def test_an_undeclared_task_is_refused(site) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        for name in ("tests_tasks:absent", "send"):
            with pytest.raises(tasks.TaskError, match="declares task"):
                tasks.enqueue_task(db, tenant_id=tenant, task=name, args={})


def test_the_typed_claim_takes_a_lane_and_the_dispatcher_reads_no_runs(
    site,
    scratch: dict[str, str],  # noqa: F811
) -> None:
    url, tenant, _ = site
    with _tenant_session(url, tenant) as db:
        _enqueue(db, tenant)
        db.commit()
    engine = create_engine(scratch["dispatcher"])
    with Session(engine) as db:
        claimed = claim_batch_by_type(
            db,
            worker_id="w",
            policy=RelayPolicy(batch_size=5),
            event_types=(tasks.task_event_type("default"),),
        )
        assert claimed == []
        claimed = claim_batch_by_type(
            db,
            worker_id="w",
            policy=RelayPolicy(batch_size=5),
            event_types=(tasks.task_event_type("bulk"),),
        )
        assert len(claimed) == 1
        db.commit()
        with pytest.raises(DBAPIError, match="permission denied"):
            db.execute(text("SELECT 1 FROM mod_timers.task_runs"))
    engine.dispose()


def test_an_unknown_outcome_is_kept_until_a_person_has_checked_it(site) -> None:
    url, tenant, _ = site
    old = text("now() - interval '30 days'")
    with _tenant_session(url, tenant) as db:
        run_id = _enqueue(db, tenant)
        db.execute(
            update(TaskRun).values(
                status="failed",
                effect_unknown=True,
                wake_event_id=None,
                finished_at=old,
            )
        )

        def purge() -> int:
            context = JobRunContext(
                tenant_id=tenant,
                module_code="durable_timers",
                job_code="finished_run_purge",
                generation=1,
                timer_id=uuid.UUID(int=0),
                idempotency_key="k",
                attempt=1,
                scheduled_for=datetime.now(UTC),
                started_at=datetime.now(UTC),
            )
            outcome = purge_finished_runs(db, TenantScope(tenant), context)
            return outcome.counters["deleted"]

        def unknown() -> list[uuid.UUID]:
            return [v.id for v in tasks.list_unknown_outcomes(db, tenant_id=tenant)]

        def mark(who: str) -> bool:
            return tasks.mark_outcome_checked(
                db, tenant_id=tenant, run_id=run_id, checked_by=who
            )

        assert purge() == 0 and unknown() == [run_id]
        with pytest.raises(tasks.TaskError):
            mark("  ")
        assert mark("staff:ann") is True
        assert mark("staff:bob") is False
        view = tasks.get_run(db, tenant_id=tenant, run_id=run_id)
        assert view is not None
        assert view.checked_by == "staff:ann" and view.checked_at is not None
        assert unknown() == []
        # The ordinary time starts at the mark.
        assert purge() == 0
        db.execute(update(TaskRun).values(checked_at=old))
        assert purge() == 1
