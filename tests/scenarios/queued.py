"""What the task worker does with a run a page or a job queued. Written new, not
run.

A read of a connection says how it ended in the run's result: the run itself
succeeds also where the read failed. So the result is asked: "read" with nothing
set aside, unless the walk expects another; a failed one with its code, written
"failed:<code>".
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol
from uuid import UUID, uuid4

from dotmac_durable_timers import worker
from dotmac_durable_timers.models import SCHEMA
from dotmac_integration.tasks import POLL
from dotmac_kernel.testing.commands import tenant_session
from sqlalchemy import Engine, text


class Running(Protocol):
    """A company's application whose queue is worked."""

    @property
    def engine(self) -> Engine: ...

    @property
    def organisation(self) -> UUID: ...


def run_queued(
    cast: Running, task: str, dedupe_like: str, *, outcome: str | None = "read"
) -> int:
    """Runs every queued run of ``task`` whose key matches, and says how many.
    ``outcome``: how each read of a connection has to end; None for runs the
    walk claims nothing about."""

    class _Runtime:
        def tenant_session(self, tenant_id):  # type: ignore[no-untyped-def]
            return tenant_session(cast.engine, tenant_id)

    ran = 0
    while True:
        token = uuid4()
        with tenant_session(cast.engine, cast.organisation) as db:
            found = db.execute(
                text(
                    f"UPDATE {SCHEMA}.task_runs SET status = 'running',"  # noqa: S608
                    " run_token = :token, wake_event_id = NULL,"
                    " lease_until = now() + interval '90 seconds'"
                    f" WHERE id = (SELECT id FROM {SCHEMA}.task_runs"
                    " WHERE dedupe_key LIKE :key AND status = 'queued' LIMIT 1)"
                    " RETURNING id, args"
                ),
                {"token": token, "key": dedupe_like},
            ).first()
        if found is None:
            return ran
        ran_as = worker.execute(
            _Runtime(),
            None,
            tenant_id=cast.organisation,
            run_id=found.id,
            token=token,
            attempt=1,
            kind="task",
            task=task,
            args=dict(found.args),
        )
        assert ran_as["outcome"] == "succeeded", ran_as
        if task == POLL and outcome is not None:
            with tenant_session(cast.engine, cast.organisation) as db:
                said = db.scalar(
                    text(f"SELECT result FROM {SCHEMA}.task_runs WHERE id = :id"),  # noqa: S608
                    {"id": found.id},
                )
            ended = said["outcome"]
            if ended == "failed":
                ended = f"failed:{said['code']}"
            assert ended == outcome, said
            if outcome == "read":
                assert said["set_aside"] == 0, said
        ran += 1


@contextmanager
def queues_a_run(
    cast: Running, task: str, dedupe_like: str, *, outcome: str = "read"
) -> Iterator[None]:
    """What is pressed inside queues a run, and it succeeds. What already waited
    is run first, so that an older run can't pass for this press's."""
    run_queued(cast, task, dedupe_like, outcome=None)
    yield
    ran = run_queued(cast, task, dedupe_like, outcome=outcome)
    assert ran, f"nothing was queued: {task}"


def money_settles(cast: Running) -> None:
    """A confirmed payment goes on its account, then pays the charge that waits."""
    assert run_queued(cast, "money_flows:settle", "money_flows.settle:%") == 1
    run_queued(cast, "money_flows:settled", "money_flows.settled:%")
