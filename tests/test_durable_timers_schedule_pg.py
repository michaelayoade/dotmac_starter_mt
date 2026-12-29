"""An administrator's schedule over the declared one."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_durable_timers import admin, jobs
from dotmac_durable_timers.jobs import get_state
from dotmac_durable_timers.service import current_timer
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from sqlalchemy import select, text

from tests.test_durable_timers_isolation import scratch  # noqa: F401
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    World,
    _vocabulary,
    world,
)


def _view(world: World, code: str) -> admin.JobView:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        views = admin.list_jobs(db, tenant_id=world.tenant, catalogue=world.catalogue)
    return next(v for v in views if v.job_code == code)


def test_the_change_lies_over_the_declared_schedule(world: World) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    now = datetime.now(UTC)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        moved = admin.set_schedule(
            db,
            tenant_id=world.tenant,
            entry=entry,
            now=now,
            interval_seconds=600,
        )
    assert moved == ("every 3600s", "every 600s")
    view = _view(world, "ok")
    assert (view.cadence, view.default_cadence, view.schedule_changed) == (
        "every 600s",
        "every 3600s",
        True,
    )
    assert view.next_due_at is not None
    assert view.next_due_at - now == timedelta(seconds=600)

    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.reset_schedule(db, tenant_id=world.tenant, entry=entry, now=now)
    view = _view(world, "ok")
    assert (view.cadence, view.schedule_changed) == ("every 3600s", False)
    assert view.next_due_at is not None
    assert view.next_due_at - now == timedelta(seconds=3600)


def test_a_refused_change_stores_nothing(world: World) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        with pytest.raises(BadRequestError):
            admin.set_schedule(
                db,
                tenant_id=world.tenant,
                entry=entry,
                now=datetime.now(UTC),
                interval_seconds=10,
            )
        assert get_state(db, world.tenant, entry) is None


def test_a_job_that_cannot_be_paused_keeps_its_schedule(world: World) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    fixed = type(entry)(
        entry.module_code,
        type(entry.spec)(
            code=entry.spec.code,
            handler=entry.spec.handler,
            plane="tenant",
            interval_seconds=3600,
            pausable=False,
        ),
    )
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        with pytest.raises(ConflictError):
            admin.set_schedule(
                db,
                tenant_id=world.tenant,
                entry=fixed,
                now=datetime.now(UTC),
                interval_seconds=600,
            )


@pytest.mark.parametrize("second", [{"interval_seconds": 900}, {"cron": "0 * * * *"}])
def test_the_second_of_two_changes_is_told_to_reload(
    world: World, second: dict
) -> None:
    """Two at once, on a job with no stored state yet."""
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    outcome: list[object] = []

    def other() -> None:
        try:
            with world.tenant_runtime.tenant_session(world.tenant) as db:
                outcome.append(
                    admin.set_schedule(
                        db,
                        tenant_id=world.tenant,
                        entry=entry,
                        now=datetime.now(UTC),
                        seen="every 3600s",
                        **second,
                    )
                )
        except Exception as exc:
            outcome.append(exc)

    thread = threading.Thread(target=other)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.set_schedule(
            db,
            tenant_id=world.tenant,
            entry=entry,
            now=datetime.now(UTC),
            interval_seconds=600,
            seen="every 3600s",
        )
        thread.start()
        thread.join(1)
        assert thread.is_alive(), "the second did not wait for the first"
    thread.join(30)
    assert isinstance(outcome[0], ConflictError), outcome
    assert "reload" in str(outcome[0])
    assert _view(world, "ok").cadence == "every 600s"
    # With what is there now it goes through, and says what really changed.
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        moved = admin.set_schedule(
            db,
            tenant_id=world.tenant,
            entry=entry,
            now=datetime.now(UTC),
            interval_seconds=900,
            seen="every 600s",
        )
    assert moved == ("every 600s", "every 900s")


def test_resuming_during_a_change_plans_by_the_new_schedule(world: World) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    now = datetime.now(UTC)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.pause(db, tenant_id=world.tenant, entry=entry, now=now, actor="a")

    def resume() -> None:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            admin.resume(db, tenant_id=world.tenant, entry=entry, now=now)

    thread = threading.Thread(target=resume)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.set_schedule(
            db,
            tenant_id=world.tenant,
            entry=entry,
            now=now,
            interval_seconds=600,
        )
        thread.start()
        thread.join(1)
        assert thread.is_alive(), "the resume did not wait for the change"
    thread.join(20)
    view = _view(world, "ok")
    assert view.next_due_at is not None
    assert view.next_due_at - now == timedelta(seconds=600)


def test_a_cron_text_too_long_to_store_is_refused(world: World) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    long = ",".join(["0"] * 70) + " * * * *"
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        with pytest.raises(BadRequestError, match="at most 120"):
            admin.set_schedule(
                db,
                tenant_id=world.tenant,
                entry=entry,
                now=datetime.now(UTC),
                cron=long,
            )


@pytest.mark.parametrize("command", ["pause", "run_now"])
def test_two_first_commands_at_once_are_taken_in_turn(
    world: World, command: str
) -> None:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    now = datetime.now(UTC)
    more: dict[str, str] = {"actor": "a"} if command == "pause" else {}
    failed: list[Exception] = []

    def press(db) -> None:
        getattr(admin, command)(
            db, tenant_id=world.tenant, entry=entry, now=now, **more
        )

    def other() -> None:
        try:
            with world.tenant_runtime.tenant_session(world.tenant) as db:
                press(db)
        except Exception as exc:
            failed.append(exc)

    thread = threading.Thread(target=other)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        press(db)
        thread.start()
        thread.join(1)
        assert thread.is_alive(), "the second did not wait for the first"
    thread.join(20)
    assert failed == []


def test_the_regular_round_does_not_undo_a_run_now(world: World) -> None:
    """Pressed after the round has looked and before it plans the job."""
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    now = datetime.now(UTC)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        found = jobs.jobs_to_arm(db, tenant_id=world.tenant, catalogue=world.catalogue)
    assert entry in found
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.run_now(db, tenant_id=world.tenant, entry=entry, now=now)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        assert not jobs.arm_if_needed(db, tenant_id=world.tenant, entry=entry, now=now)
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        planned = current_timer(
            db, scope=TenantScope(world.tenant), identity=entry.identity
        )
    assert planned is not None and planned.due_at == now


def _planned(world: World, entry: jobs.JobEntry) -> datetime | None:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        timer = current_timer(
            db, scope=TenantScope(world.tenant), identity=entry.identity
        )
        return None if timer is None else timer.due_at


def _entry(world: World) -> jobs.JobEntry:
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    return entry


def _change(world: World, change, now: datetime, **values: object) -> None:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        change(db, tenant_id=world.tenant, entry=_entry(world), now=now, **values)


def _until_one_waits(world: World) -> None:
    """Until a transaction of this test's database waits for a lock."""
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 20
    while True:
        # As the role that waits: another one is not shown what it waits for.
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            if db.scalar(waiting):
                return
        assert time.monotonic() < deadline, "nobody waited"
        time.sleep(0.05)


def test_a_new_schedule_keeps_a_run_that_is_already_due(world: World) -> None:
    entry = _entry(world)
    pressed = datetime.now(UTC)
    # Not due yet: planned anew by the changed schedule.
    _change(world, jobs.arm, pressed)
    _change(world, admin.set_schedule, pressed, interval_seconds=7200)
    assert _planned(world, entry) == pressed + timedelta(seconds=7200)
    _change(world, admin.run_now, pressed)
    later = pressed + timedelta(seconds=2)
    _change(world, admin.set_schedule, later, interval_seconds=5400)
    assert _planned(world, entry) == pressed
    _change(world, admin.reset_schedule, later)
    assert _planned(world, entry) == pressed


def test_a_change_that_waited_for_a_run_now_keeps_it(world: World) -> None:
    entry = _entry(world)
    _change(world, jobs.arm, datetime.now(UTC))
    asked = threading.Event()

    def change() -> None:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            db.execute(select(1))  # its transaction begins before the press
            now = datetime.now(UTC)
            asked.set()
            assert go_on.wait(20)
            admin.set_schedule(
                db, tenant_id=world.tenant, entry=entry, now=now, interval_seconds=600
            )

    go_on = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            changed = pool.submit(change)
            assert asked.wait(20)
            pressed = datetime.now(UTC)
            admin.run_now(db, tenant_id=world.tenant, entry=entry, now=pressed)
            go_on.set()
            _until_one_waits(world)
        changed.result(timeout=20)
    assert _planned(world, entry) == pressed


@pytest.mark.parametrize("saved", [True, False], ids=["saved", "being saved"])
def test_the_next_run_follows_a_schedule_changed_while_it_is_planned(
    world: World, saved: bool
) -> None:
    entry = _entry(world)
    now = datetime.now(UTC)
    _change(
        world,
        lambda db, *, tenant_id, entry, now: jobs.ensure_state(
            db, tenant_id, entry, now=now
        ),
        now,
    )
    seen, go_on = threading.Event(), threading.Event()

    def plan() -> None:
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            state = get_state(db, world.tenant, entry)  # as a delivery does
            assert state is not None and state.override_interval_seconds is None
            seen.set()
            assert go_on.wait(20)
            jobs.arm(db, tenant_id=world.tenant, entry=entry, now=now)

    with ThreadPoolExecutor(max_workers=1) as pool:
        planner = pool.submit(plan)
        assert seen.wait(20)
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            admin.set_schedule(
                db, tenant_id=world.tenant, entry=entry, now=now, interval_seconds=600
            )
            if not saved:
                go_on.set()
                _until_one_waits(world)
        go_on.set()
        planner.result(timeout=20)
    assert _planned(world, entry) == now + timedelta(seconds=600)


def test_a_schedule_changed_during_a_pause_counts_once_resumed(world: World) -> None:
    entry = _entry(world)
    now = datetime.now(UTC)
    changed, resumed = now + timedelta(seconds=10), now + timedelta(seconds=20)
    # Nothing planned yet: a paused job plans nothing.
    _change(world, admin.pause, now, actor="a")
    _change(world, admin.set_schedule, changed, interval_seconds=1200)
    assert _planned(world, entry) is None
    _change(world, admin.resume, resumed)
    assert _planned(world, entry) == resumed + timedelta(seconds=1200)

    _change(world, admin.pause, now, actor="a")
    _change(world, admin.set_schedule, changed, interval_seconds=600)
    _change(world, admin.resume, resumed)
    assert _planned(world, entry) == changed + timedelta(seconds=600)

    # Asked for before the pause: it stays, and comes at once when resumed.
    _change(world, admin.run_now, now)
    _change(world, admin.pause, now, actor="a")
    _change(world, admin.set_schedule, changed, interval_seconds=900)
    _change(world, admin.resume, resumed)
    assert _planned(world, entry) == now
