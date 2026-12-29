"""A scheduled job that reads one snapshot (``JobSpec.snapshot``)."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator

import dotmac_durable_timers.execution as execution_module
import pytest
from dotmac_durable_timers import tasks, worker
from dotmac_durable_timers.execution import (
    install_job_specs,
    lengthen_lease,
    renew_runs,
    start_run,
)
from dotmac_durable_timers.jobs import JobCatalogue, JobEntry, JobOutcome
from dotmac_kernel.jobs import JobSpec, JobSpecError
from dotmac_kernel.planes import ModulePlane
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import scratch  # noqa: F401
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    World,
    _vocabulary,
    world,
)

SPEC = JobSpec(
    code="figures",
    handler="tests.test_durable_timers_snapshot_pg:figures",
    plane=ModulePlane.TENANT,
    interval_seconds=3600,
    snapshot=True,
)

#: What another transaction does while the job is between its two reads.
_meanwhile: list[Callable[[Session], None]] = []
_seen: list[object] = []
_token: list[uuid.UUID] = []
_runs: list[uuid.UUID] = []


def figures(db: Session, scope: object, context: object) -> JobOutcome:
    read = text("SELECT n FROM public.snapshot_probe WHERE id = 1")
    _seen.append(db.connection().get_isolation_level())
    _seen.append(db.scalar(read))
    for act in _meanwhile:
        act(db)
    _seen.append(db.scalar(read))
    db.execute(text("INSERT INTO public.snapshot_probe VALUES (2, 1)"))
    return JobOutcome()


@pytest.fixture
def probe(world: World) -> Iterator[World]:
    world.sql("CREATE TABLE public.snapshot_probe (id int PRIMARY KEY, n int)")
    world.sql("GRANT SELECT, INSERT, UPDATE ON public.snapshot_probe TO PUBLIC")
    world.sql("INSERT INTO public.snapshot_probe VALUES (1, 1)")
    before = dict(execution_module._job_specs)
    install_job_specs({("tests_snapshot", SPEC.code): SPEC})
    _meanwhile.clear()
    _seen.clear()
    yield world
    execution_module._job_specs.clear()
    execution_module._job_specs.update(before)


def _run(world: World) -> tuple[dict[str, object], uuid.UUID]:
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        run_id = tasks.queue_job_run(
            db,
            tenant_id=world.tenant,
            module_code="tests_snapshot",
            job_code=SPEC.code,
            lane="jobs",
            args={
                "generation": 1,
                "timer_id": str(uuid.uuid4()),
                "scheduled_for": "2026-01-01T00:00:00Z",
            },
        )
    assert run_id is not None
    _runs.append(run_id)
    wake = world.run(run_id).wake_event_id
    assert wake is not None
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        started = start_run(
            db, tenant_id=world.tenant, run_id=run_id, event_id=wake, runner="t"
        )
    _token.append(started.token)  # type: ignore[union-attr]
    outcome = worker.execute(
        world.tenant_runtime,
        JobCatalogue([JobEntry("tests_snapshot", SPEC)]),
        tenant_id=world.tenant,
        run_id=run_id,
        token=started.token,  # type: ignore[union-attr]
        attempt=1,
        kind="job",
        task=f"tests_snapshot:{SPEC.code}",
        args=started.args,  # type: ignore[union-attr]
    )
    return outcome, run_id


def _rows(world: World) -> int:
    with world.admin.connect() as connection:
        return connection.execute(
            text("SELECT count(*) FROM public.snapshot_probe")
        ).scalar_one()


def test_both_reads_see_the_start_and_renewal_passes_over_the_run(
    probe: World,
) -> None:
    renewals = []

    def meanwhile(db: Session) -> None:
        probe.sql("UPDATE public.snapshot_probe SET n = 2 WHERE id = 1")
        with probe.tenant_runtime.tenant_session(probe.tenant) as other:
            renewals.append(
                renew_runs(other, tenant_id=probe.tenant, tokens=[_token[-1]])
            )

    _meanwhile.append(meanwhile)
    outcome, run_id = _run(probe)
    assert outcome == {"outcome": "succeeded"}
    assert _seen == ["REPEATABLE READ", 1, 1]
    # passed over, not lost, and not written under the job
    assert renewals[0].renewed == frozenset()
    assert renewals[0].held == {_token[-1]}
    assert probe.status(run_id) == "succeeded"


def test_stop_says_it_cannot_and_the_transaction_is_bounded(probe: World) -> None:
    said: list[object] = []

    def meanwhile(db: Session) -> None:
        said.append(db.scalar(text("SHOW idle_in_transaction_session_timeout")))
        with probe.tenant_runtime.tenant_session(probe.tenant) as other:
            with pytest.raises(tasks.TaskError, match="ends by itself"):
                tasks.cancel_run(other, tenant_id=probe.tenant, run_id=_runs[-1])

    _meanwhile.append(meanwhile)
    outcome, run_id = _run(probe)
    assert outcome == {"outcome": "succeeded"}
    assert said == ["5min"]
    assert probe.run(run_id).cancel_requested_at is None


def test_renewal_keeps_the_later_lease(probe: World) -> None:
    run_id = probe.queue("work")
    wake = probe.run(run_id).wake_event_id
    assert wake is not None
    with probe.tenant_runtime.tenant_session(probe.tenant) as db:
        started = start_run(
            db, tenant_id=probe.tenant, run_id=run_id, event_id=wake, runner="t"
        )
    token = started.token  # type: ignore[union-attr]
    with probe.tenant_runtime.tenant_session(probe.tenant) as db:
        assert lengthen_lease(
            db, tenant_id=probe.tenant, run_id=run_id, token=token, seconds=900
        )
    long = probe.run(run_id).lease_until
    with probe.tenant_runtime.tenant_session(probe.tenant) as db:
        renewal = renew_runs(db, tenant_id=probe.tenant, tokens=[token])
    assert renewal.renewed == {token}
    assert probe.run(run_id).lease_until == long


@pytest.mark.parametrize("swallowed", [False, True])
def test_a_row_changed_underneath_leaves_nothing(probe: World, swallowed: bool) -> None:
    write = text("UPDATE public.snapshot_probe SET n = 9 WHERE id = 1")

    def meanwhile(db: Session) -> None:
        probe.sql("UPDATE public.snapshot_probe SET n = 2 WHERE id = 1")
        if not swallowed:
            db.execute(write)
            return
        try:
            with db.begin_nested():
                db.execute(write)
        except DBAPIError:
            pass

    _meanwhile.append(meanwhile)
    outcome, _run_id = _run(probe)
    assert (outcome["outcome"], outcome["retryable"]) == ("failed", True)
    assert _rows(probe) == 1


@pytest.mark.parametrize(
    "more", [{"mode": "own_session"}, {"plane": ModulePlane.PLATFORM}]
)
def test_a_snapshot_job_is_one_transaction_of_an_organisation(more: dict) -> None:
    values = {
        "code": "x",
        "handler": SPEC.handler,
        "plane": ModulePlane.TENANT,
        "interval_seconds": 60,
        "snapshot": True,
        **more,
    }
    with pytest.raises(JobSpecError):
        JobSpec(**values)
