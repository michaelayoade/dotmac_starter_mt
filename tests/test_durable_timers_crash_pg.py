"""Processes really killed at each step, and a database restart during work.

Every case ends with the effect recorded once, or, for work that is not safe to
repeat, not at all and the run failed as ``OutcomeUnknown``.
"""

# ruff: noqa: F811 - the shared fixtures are imported and then named as arguments

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
import uuid
import warnings
from pathlib import Path

import pytest
from dotmac_durable_timers import tasks
from dotmac_durable_timers.run import child_environment
from sqlalchemy.engine import make_url

from tests.test_durable_timers_isolation import scratch  # noqa: F401
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    ASSEMBLY,
    ROOT,
    SOURCE,
    World,
    _vocabulary,
    world,
)

_ENDED = {"succeeded", "failed", "cancelled"}


def _due_now(world: World) -> None:
    """Skip backoffs, without touching what a run or its event says it is."""
    world.sql(
        "UPDATE mod_timers.task_runs SET due_at = now() "
        "WHERE status = 'waiting' AND due_at > now()"
    )
    world.sql(
        "UPDATE outbox_events SET available_at = now() "
        "WHERE status = 'pending' AND available_at > now()"
    )


def _until_ended(world: World, run_id: uuid.UUID, supervisor, seconds=90) -> None:
    deadline = time.monotonic() + seconds
    poke = 0.0
    while world.status(run_id) not in _ENDED:
        assert time.monotonic() < deadline, world.states()
        if time.monotonic() >= poke:
            poke = time.monotonic() + 1
            _due_now(world)
        supervisor.step(0.05)


def _expected(world: World, run_id: uuid.UUID, task: str, survived: bool) -> None:
    run = world.run(run_id)
    if task == "once" and not survived:
        assert (run.status, run.last_error_type) == ("failed", "OutcomeUnknown")
        assert world.effects() == []
    else:
        assert run.status == "succeeded", world.states()
        assert world.effects() == [str(run_id)]


CHILD_POINTS = ("execute:before", "finish:before", "finish:after", "execute:after")


@pytest.mark.parametrize("task", ["free", "once"])
@pytest.mark.parametrize("point", CHILD_POINTS)
def test_a_child_killed_at_each_step(
    world: World, tmp_path: Path, point: str, task: str
) -> None:
    run_id = world.queue(task)
    flag = tmp_path / "killed"
    env = dict(child_environment(os.environ))
    env.update(PROBE_KILL_AT=point, PROBE_KILL_FLAG=str(flag))
    supervisor = world.supervisor(
        child_env=env, child_target="tests.task_runner_probe:serve_with_kills"
    )
    _until_ended(world, run_id, supervisor)
    assert flag.exists(), "the kill point was never reached"
    # After the commit the work is done; its effect stays and it is not repeated.
    committed = point == "execute:after"
    _expected(world, run_id, task, survived=committed)
    assert world.run(run_id).crash_count == (0 if committed else 1)


PARENT_POINTS = {
    # point: (object, name), and whether an unrepeatable run still runs.
    "start:before": ("supervisor", "start_run", True),
    "start:after": ("supervisor", "start_run", True),
    "close:before": ("Supervisor", "_close", False),
    "close:after": ("Supervisor", "_close", False),
    "done:before": ("Supervisor", "_done", True),
}


def _runner_script(world: World, tmp_path: Path, hook: str = "") -> Path:
    """A runner to start as its own process; ``hook`` runs before it does."""
    script = tmp_path / "runner.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import os, sys, time
            sys.path[:0] = {sys.path!r}
            from tests.test_durable_timers_supervisor_pg import ASSEMBLY, SOURCE, FAST
            from tests import task_runner_probe as probe
            from dotmac_durable_timers import supervisor as module
            from dotmac_durable_timers.run import child_environment, parent_url
            from dotmac_kernel.outbox_event_types import (
                OutboxEventTypeRegistry, install_outbox_event_types)
            from dotmac_kernel.session_runtime import DatabaseRuntime
            install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(
                [probe.timers_module, probe.probe_module]))
            {hook}
            tenant = DatabaseRuntime.from_urls(
                database_url=parent_url({world.urls["tenant"]!r}))
            dispatcher = DatabaseRuntime.from_urls(
                database_url=parent_url({world.urls["dispatcher"]!r}))
            supervisor = module.Supervisor(
                tenant_runtime=tenant,
                dispatcher_session_factory=dispatcher.session_factory,
                child_env=child_environment(os.environ),
                child_load={{"assembly": ASSEMBLY, "source_application": SOURCE,
                            "database_url": {world.urls["tenant"]!r}}},
                settings_provider=lambda: FAST,
                declared_lanes=(), health_sink=None, runner_name="doomed")
            end = time.monotonic() + 90
            while time.monotonic() < end:
                supervisor.step(0.05)
            """
        )
    )
    return script


def _doomed_runner(world: World, tmp_path: Path, point: str) -> None:
    """A runner in its own process that SIGKILLs itself at ``point``."""
    owner, name, _ = PARENT_POINTS[point]
    target = "module" if owner == "supervisor" else "module.Supervisor"
    hook = f"probe.around({target}, {name!r}, {point.split(':')[0]!r})"
    script = _runner_script(world, tmp_path, hook)
    env = dict(os.environ)
    env.update(PROBE_KILL_AT=point, PROBE_KILL_FLAG=str(tmp_path / "killed"))
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(script)], cwd=ROOT, env=env, timeout=120, check=False
    )
    assert done.returncode == -signal.SIGKILL, "the kill point was never reached"


@pytest.mark.parametrize("task", ["free", "once"])
@pytest.mark.parametrize("point", sorted(PARENT_POINTS))
def test_a_runner_killed_at_each_step_is_taken_over(
    world: World, tmp_path: Path, point: str, task: str
) -> None:
    run_id = world.queue(task)
    _doomed_runner(world, tmp_path, point)
    _until_ended(world, run_id, world.supervisor())
    # "start:after" is before the start is committed, so nothing was started.
    # "done:before" is after the child committed.
    _expected(world, run_id, task, survived=PARENT_POINTS[point][2])


def _restart_database(world: World) -> None:
    """Restart the container that serves this test's own database, or skip."""
    name = os.environ.get("TEST_DB_CONTAINER")
    if not name:
        missed = "database restart NOT covered: TEST_DB_CONTAINER is not set"
        warnings.warn(missed, stacklevel=2)  # in the summary of every run
        pytest.skip(missed)
    published = subprocess.run(  # noqa: S603
        ["docker", "port", name, "5432/tcp"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    port = make_url(world.urls["tenant"]).port
    assert published == f"127.0.0.1:{port}", "that container is not this database"
    subprocess.run(  # noqa: S603
        ["docker", "restart", "-t", "1", name],  # noqa: S607
        capture_output=True,
        check=True,
    )
    deadline = time.monotonic() + 60
    while True:
        try:
            world.sql("SELECT 1")
            return
        except Exception:
            assert time.monotonic() < deadline, "the database did not come back"
            time.sleep(0.5)


def test_a_database_restart_during_work_loses_and_repeats_nothing(
    world: World,
) -> None:
    running = world.queue("free", device="a", do="sleep", seconds=3)
    once = world.queue("once", device="b", do="sleep", seconds=3)
    supervisor = world.supervisor()
    world.drive(
        lambda: {world.status(running), world.status(once)} == {"running"},
        supervisor,
    )
    later = [world.queue("free", device=str(n)) for n in range(4)]
    _restart_database(world)
    for run_id in (running, once, *later):
        _until_ended(world, run_id, supervisor, seconds=120)
    effects = world.effects()
    assert len(effects) == len(set(effects))
    for run_id in (running, *later):
        assert world.status(run_id) == "succeeded", world.states()
        assert str(run_id) in effects
    # Not repeatable: done once, or a person is told to check.
    run = world.run(once)
    if run.status == "succeeded":
        assert str(once) in effects
    else:
        # It keeps the error it ended with, and is marked for a person to check.
        assert run.status == "failed" and run.effect_unknown, world.states()
        assert str(once) not in effects


@pytest.mark.parametrize("task", ["send", "talk"])
def test_a_runner_killed_during_the_outside_call(
    world: World, tmp_path: Path, task: str
) -> None:
    run_id = world.queue(task, do="sleep", seconds=5)
    note = Path(f"/tmp/task-backend-{run_id}")  # noqa: S108
    script = _runner_script(world, tmp_path)
    runner = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script)], cwd=ROOT, env=dict(os.environ)
    )
    try:
        deadline = time.monotonic() + 60
        while not (note.exists() and note.read_text()):
            assert runner.poll() is None, "the runner ended by itself"
            assert time.monotonic() < deadline, world.states()
            time.sleep(0.05)
    finally:
        runner.kill()
        runner.wait()
    _until_ended(world, run_id, world.supervisor())
    note.unlink(missing_ok=True)
    run = world.run(run_id)
    if task == "send":
        # Not safe to repeat: one call, never made again, left for a person.
        assert (run.status, run.last_error_type) == ("failed", "OutcomeUnknown")
        assert world.effects() == [f"read:{run_id}"]
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            unchecked = tasks.list_unknown_outcomes(db, tenant_id=world.tenant)
        assert [r.id for r in unchecked] == [run_id]
    else:
        assert run.status == "succeeded", world.states()
        assert world.effects().count(f"write:{run_id}") == 1
