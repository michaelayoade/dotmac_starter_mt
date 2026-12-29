"""The runner's two tasks: carry a run forward, and end it when that gave up.

The application's runner calls these. Imports does not import the runner; an
application without one calls ``do_next_step`` from its own worker.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.jobs import RunFailed, TaskSpec
from dotmac_kernel.person_now import person_now
from pydantic import BaseModel
from sqlalchemy import select

from dotmac_imports.contracts import ImportIssue
from dotmac_imports.files import read_source
from dotmac_imports.host import the_host
from dotmac_imports.models import ImportRun
from dotmac_imports.service import give_up_run
from dotmac_imports.steps import do_next_step
from dotmac_imports.undo import drop_undo


class RunArgs(BaseModel):
    run_id: UUID


class UnfinishedRun(RuntimeError):
    """The run still has work; another attempt carries on."""


#: Steps of one attempt, so that an attempt ends well inside its time limit.
_STEPS: Final = 1000


def advance(sessions: Any, args: RunArgs, run_context: Any) -> None:
    host = the_host()
    tenant_id = run_context.tenant_id

    def open_file(tenant: UUID, file_id: UUID) -> bytes:
        with sessions.transaction() as db:
            return read_source(db, host.storage, tenant_id=tenant, file_id=file_id)

    with sessions.transaction() as db:
        audience = db.scalar(
            select(ImportRun.audience).where(
                ImportRun.tenant_id == tenant_id, ImportRun.id == args.run_id
            )
        )
    for _ in range(_STEPS):
        if not do_next_step(
            sessions.transaction,
            # the audience the import was asked in, and no other
            partial(person_now, audience=audience),
            tenant_id=tenant_id,
            run_id=args.run_id,
            open_file=open_file,
        ):
            return
    raise UnfinishedRun("the run has more to do")


def stop(db: Any, args: RunFailed, run_context: Any) -> None:
    """End the run its failed work was for. Changes nothing once the run has
    ended or was given other work, and says nothing about what was saved. A
    take-back that work was for saved nothing and may be pressed again."""
    drop_undo(
        db,
        run_context.tenant_id,
        UUID(str(args.args["run_id"])),
        why="Its work stopped before it was done.",
        work_id=args.run_id,
    )
    give_up_run(
        db,
        tenant_id=run_context.tenant_id,
        run_id=UUID(str(args.args["run_id"])),
        work_id=args.run_id,
        reason=ImportIssue("worker_failed", "the import stopped before it was done"),
    )


TASKS: Final[tuple[TaskSpec, ...]] = (
    TaskSpec(
        code="imports.advance",
        handler="dotmac_imports.tasks:advance",
        args_model=RunArgs,
        mode="own_session",
        safe_to_repeat=True,
        retry_on=(Exception,),
        on_failed="imports.stop",
        cancel="owner",
        description="Check or save an import.",
    ),
    TaskSpec(
        code="imports.stop",
        handler="dotmac_imports.tasks:stop",
        args_model=RunFailed,
        safe_to_repeat=True,
        retry_on=(Exception,),
        cancel="owner",
        description="End an import whose work gave up.",
    ),
)

__all__ = ["TASKS", "RunArgs", "UnfinishedRun", "advance", "stop"]
