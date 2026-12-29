"""Plant changes and approvals together: a change waits for the approval
process. With approvals not installed or switched off, a change that needs an
approval is refused (`plant_changes.ask`)."""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_approvals import (
    SUBMITTER,
    DecisionAction,
    Definition,
    KernelPeople,
    People,
    ProcessDeclaration,
    RunState,
    RunView,
    Shown,
    Step,
    StepKind,
    Who,
    WhoKind,
    record_vote,
    start_run,
    take_clearance,
)
from dotmac_approvals.registry import PROCESS_POINT, Ballot, RegisteredProcess
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant.models import Change
from dotmac_fiber_plant.plant_changes import (
    APPROVAL_POINT,
    CHANGE_PERMISSION,
    PlantChangeError,
    apply_change,
    digest,
)

PROCESS: Final = ProcessDeclaration(
    code="fiber_plant.change",
    subject_type="fiber_plant.change",
    facts=(),
    own_people=(SUBMITTER,),
    commands=("fiber_plant.change.apply",),
    act_permission=CHANGE_PERMISSION,
    title="Fibre plant change",
    default_definition=Definition(
        otherwise=(
            Step(
                StepKind.APPROVAL,
                "Administrator",
                (Who(WhoKind.ROLE, "network_manager"),),
            ),
        )
    ),
)


def submit(db: Session, row: Change, actor: UUID, now: datetime) -> None:
    """Put a recorded change forward; apply it where nothing has to be decided."""
    run = start_run(
        db,
        tenant_id=row.tenant_id,
        declaration=PROCESS,
        subject_id=str(row.id),
        content_digest=row.desired_fingerprint,
        command=PROCESS.commands[0],
        submitted_by=actor,
        own_people={},
        facts={},
        idempotency_key=f"fiber_plant.change:{row.id}",
        people=KernelPeople(db, row.tenant_id),
        title=row.code,
    )
    row.approval_run_id = run.id
    db.flush()
    if run.state == RunState.COMPLETED:
        _cleared(db, row, run, actor, now)


def _cleared(
    db: Session, row: Change, run: RunView, actor: UUID, now: datetime
) -> None:
    take_clearance(
        db,
        tenant_id=row.tenant_id,
        declaration=PROCESS,
        run_id=run.id,
        subject_id=str(row.id),
        content_digest=run.content_digest,
        command=PROCESS.commands[0],
        acted_by=actor,
        act_key=f"fiber_plant.change:{row.id}:{run.id}",
    )
    row.decided_by_ref, row.decided_at = str(actor), now
    row.approval_ref = f"approvals:{run.id}"
    apply_change(db, row, now)


def vote(
    db: Session,
    *,
    tenant_id: UUID,
    change_id: UUID,
    shown: Shown,
    vote: DecisionAction,
    actor: UUID,
    people: People,
    reason: str | None = None,
    on_behalf_of: UUID | None = None,
) -> RunView:
    if vote is DecisionAction.SEND_BACK:
        # a proposed change has no way back to whoever asked: refuse it instead
        raise PlantChangeError("a plant change is approved or refused")
    run = record_vote(
        db,
        tenant_id=tenant_id,
        declaration=PROCESS,
        subject_id=str(change_id),
        shown=shown,
        actor_id=actor,
        vote=vote,
        people=people,
        reason=reason,
        on_behalf_of=on_behalf_of,
    )
    row = db.scalar(
        select(Change)
        .where(Change.tenant_id == tenant_id, Change.id == change_id)
        .with_for_update()
    )
    if row is None or row.state != "proposed" or row.approval_run_id != run.id:
        raise PlantChangeError("this change is no longer waiting on that approval")
    if digest(row) != run.content_digest:
        raise PlantChangeError("the change is not what was put forward")
    now = datetime.now().astimezone()
    if run.state == RunState.REJECTED:
        row.state = "rejected"
        row.decided_by_ref, row.decided_at = str(actor), now
        row.decision_note = (reason or "")[:500] or None
        db.flush()
    elif run.state == RunState.COMPLETED:
        _cleared(db, row, run, actor, now)
    return run


def _decide(
    db: Session, _: ProcessDeclaration, ballot: Ballot, people: People
) -> object:
    return vote(
        db,
        tenant_id=ballot.tenant_id,
        change_id=UUID(ballot.subject_id),
        shown=ballot.shown,
        vote=ballot.vote,
        actor=ballot.actor_id,
        people=people,
        reason=ballot.reason,
        on_behalf_of=ballot.on_behalf_of,
    )


def _explain(
    db: Session, tenant_id: UUID, subject_id: str
) -> tuple[tuple[str, str], ...]:
    row = db.get(Change, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id:
        return ()
    return (("Change", row.what or ""), ("Why", row.summary))


def _stands(db: Session, tenant_id: UUID, subject_id: str, run_id: UUID) -> str | None:
    row = db.get(Change, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id or row.approval_run_id != run_id:
        return None
    return digest(row) if row.state == "proposed" else None


REGISTERED: Final = RegisteredProcess(
    PROCESS.code,
    PROCESS,
    _decide,
    explain=_explain,
    stands=_stands,
    watched=((Change, "id"),),
)

module = ModuleManifest(
    code="fiber_plant_approvals",
    version="0.1.0",
    joins=("fiber_plant", "approvals"),
    effects=("none",),
    contributions=(
        Contribution(PROCESS_POINT, REGISTERED),
        Contribution(APPROVAL_POINT, Partner("fiber_plant_approvals", submit)),
    ),
)

__all__ = ["PROCESS", "REGISTERED", "module", "submit", "vote"]
