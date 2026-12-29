"""A handler that asks to be run later."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timedelta

import pytest
from dotmac_durable_timers import execution, tasks
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import scratch  # noqa: F401
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    FAST,
    World,
    _ended,
    _vocabulary,
    world,
)


def test_the_run_waits_and_no_attempt_is_used(world: World) -> None:
    run_id = world.queue("once", do="later", seconds=2)
    supervisor = world.supervisor()
    world.drive(lambda: world.status(run_id) == "waiting", supervisor)
    waiting = world.run(run_id)
    assert (waiting.attempt, waiting.postponed) == (0, 1)
    assert waiting.last_error_type == "RetryAt"
    assert world.effects() == []
    world.drive(_ended(world, run_id), supervisor)
    done = world.run(run_id)
    assert (done.status, done.attempt) == ("succeeded", 1)
    assert done.due_at - done.queued_at >= timedelta(seconds=1.5)
    assert world.effects() == [str(run_id)]


def test_asking_too_often_fails_and_nothing_is_unknown(world: World) -> None:
    world.settings = dataclasses.replace(FAST, max_postponements=2)
    run_id = world.queue("once", do="later-always")
    world.drive(_ended(world, run_id), world.supervisor())
    run = world.run(run_id)
    assert (run.status, run.last_error_type, run.postponed) == (
        "failed",
        "RetryAt",
        2,
    )
    assert not run.effect_unknown


def _held(world: World, expires_at: datetime | None = None) -> tuple[uuid.UUID, ...]:
    run_id = world.queue("free")
    token = uuid.uuid4()
    world.sql(
        "UPDATE mod_timers.task_runs SET status = 'running', run_token = :t, "
        "attempt = 1, lease_until = now() + interval '60 seconds', "
        "expires_at = :e WHERE id = :i",
        t=token,
        e=expires_at,
        i=run_id,
    )
    return run_id, token


def _postpone(world: World, run_id, token, when, **policy: int) -> str:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        return execution.postpone_run(
            db,
            tenant_id=world.tenant,
            run_id=run_id,
            token=token,
            when=when,
            policy=execution.RunPolicy(**policy),
        )


def _now(world: World) -> datetime:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        assert isinstance(db, Session)
        return execution._now(db)


def test_the_limits_of_asking_for_later(world: World) -> None:
    run_id, token = _held(world)
    assert _postpone(world, run_id, token, timedelta(days=31)) == "failed"
    assert world.run(run_id).last_error_type == "RetryAtTooFar"

    run_id, token = _held(world)
    at = _now(world) + timedelta(hours=1)
    assert _postpone(world, run_id, token, at) == "waiting"
    assert world.run(run_id).due_at - at < timedelta(seconds=2)

    run_id, token = _held(world, expires_at=_now(world) + timedelta(minutes=5))
    assert _postpone(world, run_id, token, timedelta(minutes=10)) == "expired"

    run_id, token = _held(world)
    assert _postpone(world, run_id, uuid.uuid4(), timedelta(0)) == "stale"


def test_an_instant_without_a_time_zone_is_refused() -> None:
    with pytest.raises(tasks.TaskError):
        tasks.RetryAt(datetime(2026, 1, 1))


@pytest.mark.parametrize("do", ["later-never", "later-at-never"])
def test_an_absurd_time_ends_the_run_and_the_runner_goes_on(
    world: World, do: str
) -> None:
    run_id = world.queue("once", do=do)
    supervisor = world.supervisor()
    world.drive(_ended(world, run_id), supervisor)
    run = world.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", "RetryAtTooFar")
    assert not run.effect_unknown
    after = world.queue("free")
    world.drive(_ended(world, after), supervisor)
    assert world.status(after) == "succeeded"


def test_again_now_waits_the_shortest_wait(world: World) -> None:
    run_id, token = _held(world)
    before = _now(world)
    assert _postpone(world, run_id, token, timedelta(0)) == "waiting"
    assert world.run(run_id).due_at - before >= timedelta(seconds=30)
