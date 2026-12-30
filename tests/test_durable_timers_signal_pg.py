"""PostgreSQL proofs for the end signal, progress and the owner's cancel."""

# ruff: noqa: F811 - ``site`` is the imported fixture

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import dotmac_kernel.outbox_event_types as outbox_types_module
import pytest
from dotmac_durable_timers import tasks
from dotmac_durable_timers.execution import (
    Started,
    fail_run,
    finish_run,
    is_retryable,
    postpone_run,
    record_progress,
    recover_expired,
)
from dotmac_durable_timers.models import TaskRun
from dotmac_kernel.jobs import RunFailed
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from tests.test_durable_timers_definer_pg_temp import BOTH, _scratch
from tests.test_durable_timers_execution_pg import (  # noqa: F401
    Refused,
    Site,
    _install,
    _spec,
    site,
)
from tests.test_durable_timers_isolation import (  # noqa: F401
    scratch,
)

TASK = "tests_tasks:work"
ONCE = "tests_tasks:once"
OWNED = "tests_tasks:owned"


@pytest.fixture(autouse=True)
def _vocabulary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox_types_module, "_active_registry", None)
    _install(
        _spec("work", retry_on=(Refused,), max_attempts=2, on_failed="ended"),
        _spec("once", safe_to_repeat=False, max_attempts=1, on_failed="ended"),
        _spec("owned", cancel="owner", on_failed="ended"),
        _spec(
            "ended",
            args_model=RunFailed,
            lane="urgent",
            retry_on=(Exception,),
            max_attempts=3,
            cancel="owner",
            concurrency_key="end:{status}",
        ),
    )


def _signals(site: Site) -> list[TaskRun]:
    with site.session() as db:
        found = list(db.scalars(select(TaskRun).where(TaskRun.task_code == "ended")))
        db.expunge_all()
    return found


def _one(
    site: Site,
    run_id: uuid.UUID,
    status: str,
    error: str | None,
    args: dict[str, str] | None = None,
    started: bool = True,
) -> None:
    (signal,) = _signals(site)
    assert signal.status == "queued" and signal.lane == "urgent"
    assert signal.wake_event_id is not None
    assert signal.args == {
        "run_id": str(run_id),
        "args": {"device_id": "d1"} if args is None else args,
        "status": status,
        "error_type": error,
        "started": started,
    }


def _cancel(site: Site, run_id: uuid.UUID) -> str:
    return site.move(tasks.cancel_run, run_id=run_id)


def _fail_last(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    assert site.fail(site.started(run_id), retryable=False) == "failed"
    return run_id, "failed", "Refused"


def _attempts_used(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    assert site.fail(site.started(run_id), retryable=True) == "waiting"
    assert _signals(site) == []
    site.make_due(run_id)
    assert site.fail(site.started(run_id), retryable=True) == "failed"
    return run_id, "failed", "Refused"


def _unknown(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    site.fail(site.started(run_id), retryable=False, unknown=True)
    return run_id, "failed", "OutcomeUnknown"


def _lost_not_repeatable(site: Site) -> tuple:
    run_id = site.enqueue(ONCE)
    site.expire_lease(site.started(run_id))
    site.move(recover_expired)
    return run_id, "failed", "OutcomeUnknown"


def _crash_limit(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    for _ in range(3):
        site.make_due(run_id)
        site.lose(site.started(run_id))
    return run_id, "failed", "CrashLimit"


def _expired_unstarted(site: Site) -> tuple:
    run_id = site.enqueue(TASK, expires_at=site.now() + timedelta(hours=1))
    site.sql(
        "UPDATE mod_timers.task_runs SET expires_at = now() WHERE id = :i",
        i=str(run_id),
    )
    site.start(run_id)
    return run_id, "expired", None


def _postpone(site: Site, when: timedelta, **extra: object) -> uuid.UUID:
    run_id = site.enqueue(TASK, **extra)
    started = site.started(run_id)
    site.move(postpone_run, run_id=run_id, token=started.token, when=when)
    return run_id


def _too_far(site: Site) -> tuple:
    return _postpone(site, timedelta(days=400)), "failed", "RetryAtTooFar"


def _expires_first(site: Site) -> tuple:
    expires = site.now() + timedelta(minutes=5)
    run_id = _postpone(site, timedelta(hours=1), expires_at=expires)
    return run_id, "expired", "RetryAt"


def _asked_too_often(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    site.sql(
        "UPDATE mod_timers.task_runs SET postponed = 20 WHERE id = :i", i=str(run_id)
    )
    site.move(
        postpone_run, run_id=run_id, token=started.token, when=timedelta(minutes=1)
    )
    return run_id, "failed", "RetryAt"


def _cancel_queued(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    assert _cancel(site, run_id) == tasks.CANCEL_DONE
    return run_id, "cancelled", None


def _cancel_running(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    _cancel(site, run_id)
    assert _signals(site) == []
    site.fail(started, retryable=False, error_type="Cancelled")
    return run_id, "cancelled", "Cancelled"


def _cancel_not_repeatable(site: Site) -> tuple:
    run_id = site.enqueue(ONCE)
    started = site.started(run_id)
    _cancel(site, run_id)
    site.fail(started, retryable=False, error_type="Cancelled")
    return run_id, "failed", "OutcomeUnknown"


def _cancel_then_lost(site: Site) -> tuple:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    _cancel(site, run_id)
    site.lose(started)
    return run_id, "cancelled", None


@pytest.mark.parametrize(
    "ending",
    [
        _fail_last,
        _attempts_used,
        _unknown,
        _lost_not_repeatable,
        _crash_limit,
        _expired_unstarted,
        _too_far,
        _expires_first,
        _asked_too_often,
        _cancel_queued,
        _cancel_running,
        _cancel_not_repeatable,
        _cancel_then_lost,
    ],
)
def test_every_ending_without_success_queues_the_signal_once(site, ending) -> None:
    run_id, status, error = ending(site)
    assert site.run(run_id).status == status
    never = ending in (_expired_unstarted, _cancel_queued)
    _one(site, run_id, status, error, started=not never)


def test_success_signals_nothing(site) -> None:
    done = site.enqueue(TASK)
    assert site.finish(site.started(done))
    assert _signals(site) == []


@pytest.mark.parametrize("retry", [False, True])
def test_a_refused_run_signals_once_at_its_end(site, retry: bool) -> None:
    """And says whether an earlier attempt had begun."""
    run_id = site.enqueue(TASK)
    if retry:
        assert site.fail(site.started(run_id), retryable=True) == "waiting"
        site.make_due(run_id)
    site.sql("UPDATE mod_timers.task_runs SET args = '{}' WHERE id = :i", i=str(run_id))
    site.start(run_id)
    assert _signals(site) == []  # it may still be accepted
    site.sql(
        "UPDATE mod_timers.task_runs SET refused_since = now() - interval '1 day' "
        "WHERE id = :i",
        i=str(run_id),
    )
    site.start(run_id)
    assert site.run(run_id).status == "refused"
    _one(site, run_id, "refused", "ArgumentsNotAccepted", args={}, started=retry)
    site.start(run_id)
    assert len(_signals(site)) == 1


def test_a_refused_run_signals_the_task_stored_with_it(site) -> None:
    """Its own declaration is gone, or names another task by now."""
    run_id = site.enqueue(TASK)
    _install(
        _spec("other", on_failed="elsewhere"),
        _spec(
            "elsewhere",
            args_model=RunFailed,
            retry_on=(Exception,),
            cancel="owner",
        ),
    )
    site.sql(
        "UPDATE mod_timers.task_runs SET refused_since = now() - interval '1 day' "
        "WHERE id = :i",
        i=str(run_id),
    )
    site.start(run_id)
    _one(site, run_id, "refused", "UnknownTask", started=False)


def test_a_death_between_the_end_and_the_save_loses_neither(site) -> None:
    """The process goes after the move and before its commit."""
    run_id = site.enqueue(ONCE)
    started = site.started(run_id)
    with site.session() as db:
        fail_run(
            db,
            tenant_id=site.tenant,
            run_id=run_id,
            token=started.token,
            error_type="Refused",
            retryable=False,
        )
        db.rollback()
    assert site.run(run_id).status == "running" and _signals(site) == []
    site.expire_lease(started)
    site.move(recover_expired)
    _one(site, run_id, "failed", "OutcomeUnknown")


def test_a_signal_that_cannot_be_written_keeps_the_run_from_ending(
    site, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)

    def broken(*args: object) -> None:
        raise RuntimeError("no wake-up")

    with monkeypatch.context() as patched:
        patched.setattr(tasks, "add_wake_up", broken)
        with pytest.raises(RuntimeError):
            site.fail(started, retryable=False)
    assert site.run(run_id).status == "running" and _signals(site) == []
    site.fail(started, retryable=False)
    _one(site, run_id, "failed", "Refused")


def test_a_lost_signal_run_is_started_again(site) -> None:
    """Twice is possible; never is not."""
    _fail_last(site)
    (signal,) = _signals(site)
    first = site.started(signal.id)
    site.expire_lease(first)
    site.move(recover_expired)
    site.make_due(signal.id)
    again = site.started(signal.id)
    assert isinstance(again, Started) and again.args == first.args
    assert len(_signals(site)) == 1


def test_a_signal_that_fails_is_tried_again_and_at_last_stays_visible(site) -> None:
    _fail_last(site)
    (signal,) = _signals(site)
    spec = outbox_types_module.active_outbox_event_types().task("tests_tasks", "ended")
    assert spec is not None
    for left in (2, 1, 0):
        started = site.started(signal.id)
        assert started.args == signal.args
        # Any error: the runner asks the declaration, as here.
        again = is_retryable(spec, KeyError("a fault in the handler"))
        status = site.fail(started, retryable=again, error_type="KeyError")
        assert status == ("waiting" if left else "failed")
        site.make_due(signal.id)
    assert len(_signals(site)) == 1  # no signal about a signal
    with site.session() as db:
        shown = tasks.list_runs(db, tenant_id=site.tenant, statuses=("failed",))
    assert signal.id in {run.id for run in shown}


def test_a_signal_is_not_cancelled_and_still_runs(site) -> None:
    _fail_last(site)
    (signal,) = _signals(site)
    with pytest.raises(tasks.TaskError):
        _cancel(site, signal.id)
    started = site.started(signal.id)
    with pytest.raises(tasks.TaskError):
        _cancel(site, signal.id)
    assert site.finish(started)
    assert site.run(signal.id).status == "succeeded"


def test_a_signal_keeps_the_key_and_the_trail(site) -> None:
    run_id = site.enqueue(TASK, correlation_id="trail-1")
    site.fail(site.started(run_id), retryable=False)
    (signal,) = _signals(site)
    assert signal.concurrency_key == "end:failed"
    assert signal.correlation_id == "trail-1"


def test_a_run_ends_where_its_signal_task_is_not_known(site) -> None:
    """An older or smaller process ends the run; a complete one runs the signal."""
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    _install(_spec("work", retry_on=(Refused,), max_attempts=2))
    assert site.fail(started, retryable=False) == "failed"
    _one(site, run_id, "failed", "Refused")
    (signal,) = _signals(site)
    assert signal.concurrency_key is None


def test_a_refused_signal_about_the_largest_arguments_can_be_repeated(site) -> None:
    room = tasks.DEFAULT_MAX_ARGS_BYTES - len('{"device_id": ""}')
    run_id = site.enqueue(TASK, device="d" * room)
    site.fail(site.started(run_id), retryable=False)
    (signal,) = _signals(site)
    site.sql(
        "UPDATE mod_timers.task_runs SET status = 'refused', finished_at = now() "
        "WHERE id = :i",
        i=str(signal.id),
    )
    again = site.move(tasks.repeat_run, run_id=signal.id)
    assert again is not None and site.run(again).args == signal.args


def test_a_second_move_with_the_old_token_signals_no_second_time(site) -> None:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    site.fail(started, retryable=False)
    site.fail(started, retryable=False)
    _one(site, run_id, "failed", "Refused")


def test_an_owner_task_is_not_cancelled_in_any_state(site) -> None:
    run_id = site.enqueue(OWNED)

    def refused() -> None:
        before = site.run(run_id)
        with site.session() as db:
            with pytest.raises(tasks.TaskError):
                tasks.cancel_run(db, tenant_id=site.tenant, run_id=run_id)
            db.commit()  # a caller that goes on saves nothing of it
        after = site.run(run_id)
        assert (after.status, after.cancel_requested_at) == (before.status, None)

    refused()
    started = site.started(run_id)
    refused()
    site.fail(started, retryable=False)
    refused()


def _progress(site: Site, started: Started, token: uuid.UUID, done: int) -> bool:
    return site.move(
        record_progress, run_id=started.run_id, token=token, done=done, total=9
    )


def test_only_the_current_token_writes_progress_and_a_new_attempt_resets_it(
    site,
) -> None:
    run_id = site.enqueue(TASK)
    first = site.started(run_id)
    assert not _progress(site, first, uuid.uuid4(), 1)
    assert site.run(run_id).progress_done is None
    assert _progress(site, first, first.token, 4)
    assert (site.run(run_id).progress_done, site.run(run_id).progress_total) == (4, 9)
    site.fail(first, retryable=True)
    assert not _progress(site, first, first.token, 5)
    site.make_due(run_id)
    second = site.started(run_id)
    assert site.run(run_id).progress_done is None
    assert not _progress(site, second, first.token, 6)
    assert site.run(run_id).progress_done is None


def test_a_locked_row_does_not_hold_up_a_progress_write(site) -> None:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    with site.admin.connect() as holder:
        holder.execute(
            text("SELECT 1 FROM mod_timers.task_runs WHERE id = :i FOR UPDATE"),
            {"i": run_id},
        )
        began = time.monotonic()
        with pytest.raises(OperationalError):
            _progress(site, started, started.token, 1)
        assert time.monotonic() - began < 2
        holder.rollback()


def test_the_finish_writes_the_last_reported_progress(site) -> None:
    run_id = site.enqueue(TASK)
    started = site.started(run_id)
    assert site.move(finish_run, run_id=run_id, token=started.token, progress=(9, 9))
    assert (site.run(run_id).progress_done, site.run(run_id).progress_total) == (9, 9)


def test_the_migration_goes_up_down_and_up() -> None:
    query = text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'mod_timers' "
        "AND column_name IN ('on_failed', 'on_failed_lane')"
    )

    with _scratch(BOTH) as db:

        def columns() -> int:
            engine = db.admin()
            try:
                with engine.connect() as connection:
                    return connection.execute(query).scalar_one()
            finally:
                engine.dispose()

        assert columns() == 4
        db.downgrade("dt_0008_platform_runs")
        assert columns() == 0
        db.upgrade()
        assert columns() == 4
