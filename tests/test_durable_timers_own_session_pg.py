"""Tasks that talk to something outside: no connection held, unknown when unsure."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

import dataclasses
import time
import uuid
from pathlib import Path

import pytest
from dotmac_durable_timers import tasks, worker
from sqlalchemy import text

from tests.test_durable_timers_isolation import scratch  # noqa: F401
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    FAST,
    World,
    _ended,
    _vocabulary,
    world,
)


def _unchecked(world: World) -> list[uuid.UUID]:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        runs = tasks.list_unknown_outcomes(db, tenant_id=world.tenant)
    return [run.id for run in runs]


def _finish(world: World, task: str, **args: object) -> uuid.UUID:
    run_id = world.queue(task, **args)
    world.drive(_ended(world, run_id), world.supervisor())
    return run_id


def test_no_connection_is_held_while_talking(world: World) -> None:
    run_id = world.queue("talk", do="sleep", seconds=3)
    note = Path(f"/tmp/task-backend-{run_id}")  # noqa: S108
    supervisor = world.supervisor()
    world.drive(lambda: note.exists() and note.read_text() != "", supervisor)
    with world.admin.connect() as connection:
        left = connection.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"),
            {"pid": int(note.read_text())},
        ).scalar_one()
    assert world.status(run_id) == "running"
    assert left == 0
    world.drive(_ended(world, run_id), supervisor)
    assert world.status(run_id) == "succeeded"
    assert sorted(world.effects()) == [f"read:{run_id}", f"write:{run_id}"]
    note.unlink()


def test_an_unrepeatable_call_lost_while_talking_is_unknown(world: World) -> None:
    run_id = _finish(world, "send", do="die")
    run = world.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", "OutcomeUnknown")
    assert world.effects() == [f"read:{run_id}"]
    assert _unchecked(world) == [run_id]


@pytest.mark.parametrize("task", ["send", "talk"])
def test_a_handler_that_cannot_tell_is_not_tried_again(world: World, task: str) -> None:
    run_id = _finish(world, task, do="unsure")
    run = world.run(run_id)
    assert (run.status, run.last_error_type, run.attempt) == (
        "failed",
        "OutcomeUnknown",
        1,
    )
    assert _unchecked(world) == [run_id]


def test_the_database_ends_a_transaction_held_while_talking(world: World) -> None:
    world.settings = dataclasses.replace(FAST, idle_transaction_seconds=1)
    run_id = _finish(world, "send", do="inside", seconds=3)
    assert world.status(run_id) == "failed"
    assert world.effects() == [f"read:{run_id}"]


@pytest.mark.parametrize(
    ("do", "error"),
    [
        ("late", "RuntimeError"),
        ("nested", "RuntimeError"),
        ("commit", "HandlerCommitted"),
    ],
)
def test_a_block_cannot_be_reused_nested_or_committed(
    world: World, do: str, error: str
) -> None:
    run_id = _finish(world, "send", do=do)
    run = world.run(run_id)
    assert (run.status, run.last_error_type) == ("failed", error)
    assert world.effects() == [f"read:{run_id}"]


def test_a_run_no_longer_held_writes_nothing(world: World) -> None:
    run_id = world.queue("talk")
    outcome = worker.execute(
        world.tenant_runtime,
        world.catalogue,
        tenant_id=world.tenant,
        run_id=run_id,
        token=uuid.uuid4(),
        attempt=1,
        kind="task",
        task="tests_tasks:talk",
        args={},
    )
    assert outcome == {"outcome": worker.REFUSED}
    assert world.effects() == []


@pytest.mark.parametrize("do", ["long-block", "many-blocks"])
@pytest.mark.parametrize("task", ["talk", "send"])
def test_a_healthy_run_in_its_blocks_is_renewed(
    world: World, task: str, do: str
) -> None:
    """Longer than the abandon time, inside one block or in blocks back to back."""
    run_id = _finish(world, task, do=do, seconds=FAST.abandon_seconds + 2)
    run = world.run(run_id)
    assert (run.status, run.attempt, run.crash_count) == ("succeeded", 1, 0)
    assert world.effects().count(f"read:{run_id}") == 1


def test_a_cancel_gets_into_an_open_block(world: World) -> None:
    run_id = world.queue("talk", do="long-block", seconds=8)
    supervisor = world.supervisor()
    world.drive(lambda: f"read:{run_id}" in world.effects(), supervisor)
    time.sleep(1)  # the second block is open by now
    began = time.monotonic()
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        tasks.cancel_run(db, tenant_id=world.tenant, run_id=run_id)
    assert time.monotonic() - began < 3, "the cancel waited for the block"
    world.drive(_ended(world, run_id), supervisor)
    run = world.run(run_id)
    assert (run.status, run.crash_count) == ("cancelled", 0)
    assert world.effects() == [f"read:{run_id}"]
