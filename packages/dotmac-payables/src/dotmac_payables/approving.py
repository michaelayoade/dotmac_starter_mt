"""A bill above what was received waits for approval: who may give it is the
organisation's, through ``dotmac-approvals``. The person who asked may approve
unless the organisation says otherwise."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_approvals import (
    DecisionAction,
    Definition,
    KernelPeople,
    ProcessDeclaration,
    RegisteredProcess,
    RunState,
    Shown,
    Step,
    StepKind,
    Who,
    WhoKind,
    get_run,
    lock_run,
    record_vote,
    start_run,
)
from dotmac_kernel.commands import Ground, Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import STAFF

APPROVE_EXCESS = "payables.supplier_bill.approve_excess"
CLEARANCE = "approvals.clearance"

PROCESS = ProcessDeclaration(
    code="payables.bill_above_receipt",
    subject_type="payables.supplier_bill",
    facts=(),
    own_people=(),
    commands=("payables.bill_above_receipt.book",),
    act_permission=APPROVE_EXCESS,
    title="Bill above what was received",
    kind="supplier_bill",
    default_definition=Definition(
        otherwise=(
            Step(
                StepKind.APPROVAL, "Approver", (Who(WhoKind.ROLE, "head_of_finance"),)
            ),
        )
    ),
)


def ask(ctx: ListContext, bill_id: UUID, content: str, *, after: str = "") -> str:
    run = start_run(
        ctx.db,
        tenant_id=ctx.tenant_id,
        declaration=PROCESS,
        subject_id=str(bill_id),
        content_digest=content,
        command=PROCESS.commands[0],
        submitted_by=UUID(ctx.actor_id),
        own_people={},
        facts={},
        # a bill sent back and asked again is a new run, unchanged or not
        idempotency_key=f"bill_above_receipt:{bill_id}:{content}:{after}",
        people=KernelPeople(ctx.db, ctx.tenant_id),
        title=PROCESS.title,
    )
    return str(run.id)


def _voted(
    ctx: ListContext,
    bill_id: UUID,
    run_id: str,
    content: str,
    vote: DecisionAction,
    reason: str = "",
) -> Any:
    """The run after this person's vote, if it was still open, and whether
    this call recorded it."""
    run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=UUID(run_id))
    voted = run.state == RunState.OPEN
    if voted:
        run = record_vote(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=PROCESS,
            subject_id=str(bill_id),
            shown=Shown(run.id, content, run.current_position or 0),
            actor_id=UUID(ctx.actor_id),
            vote=vote,
            reason=reason or None,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )
    return run, voted


def approved(
    ctx: ListContext, bill_id: UUID, run_id: str | None, content: str
) -> tuple[bool, bool]:
    """This person's yes: whether the run is complete, and whether their vote
    was taken now. The booking command takes the run as its ground."""
    if not run_id:
        return False, False
    run, voted = _voted(ctx, bill_id, run_id, content, DecisionAction.APPROVE)
    return bool(run.state == RunState.COMPLETED), voted


def refused(
    ctx: ListContext,
    bill_id: UUID,
    run_id: str,
    content: str,
    vote: DecisionAction,
    reason: str,
) -> str | None:
    """This person's no, or send back: how the run ended by it, "rejected" or
    "sent_back", or None while it is still open."""
    run, _ = _voted(ctx, bill_id, run_id, content, vote, reason)
    if run.state in (RunState.REJECTED, RunState.SENT_BACK):
        return str(run.state.value)
    return None


def hold(ctx: ListContext, run_id: str) -> None:
    """The run is locked before the bill: the order a vote takes them in."""
    lock_run(ctx.db, tenant_id=ctx.tenant_id, run_id=UUID(run_id))


def still_open(db: Any, tenant_id: UUID, run_id: str) -> bool:
    run = get_run(db, tenant_id=tenant_id, run_id=UUID(run_id))
    return bool(run.state == RunState.OPEN)


def ground(run_id: str) -> Ground:
    return Ground(CLEARANCE, UUID(run_id))


def _decide(db: Any, process: Any, ballot: Any, people: Any) -> None:
    """A vote from the approvals inbox: the same road as the page. Being asked
    to decide is the right; the voter needs none of payables' own for the step."""
    from dotmac_kernel.record_actions import carry_out

    from dotmac_payables.actions import refuse_by_vote
    from dotmac_payables.records import SupplierBill

    ctx = ListContext(
        db=db,
        tenant_id=ballot.tenant_id,
        actor=None,
        actor_id=str(ballot.actor_id),
        now=datetime.now(UTC),
        permissions=frozenset({APPROVE_EXCESS}),
        audience=STAFF,
    )
    bill_id = UUID(ballot.subject_id)
    key = Key("form", f"vote:{ballot.shown.run_id}:{ballot.actor_id}")
    if ballot.vote == DecisionAction.APPROVE:
        carry_out(ctx, SupplierBill, "approve", bill_id, key=key)
    else:
        refuse_by_vote(ctx, bill_id, ballot.vote, ballot.reason or "", key)


def _stands(db: Any, tenant_id: UUID, subject_id: str, run_id: UUID) -> str | None:
    from dotmac_payables.actions import _content
    from dotmac_payables.records import SupplierBill

    bill = db.get(SupplierBill, UUID(subject_id))
    if bill is None or bill.tenant_id != tenant_id:
        return None
    if bill.status != "waiting" or str(bill.approval_run) != str(run_id):
        return None
    return _content(db, tenant_id, bill.id)


def _watched() -> tuple[tuple[type, str], ...]:
    from dotmac_payables.records import SupplierBill

    return ((SupplierBill, "id"),)


APPROVAL = RegisteredProcess(
    code=PROCESS.code,
    declaration=PROCESS,
    decide=_decide,
    votes=tuple(DecisionAction),
    send_back=_decide,
    stands=_stands,
    watched=_watched(),
)

__all__ = [
    "APPROVAL",
    "APPROVE_EXCESS",
    "CLEARANCE",
    "PROCESS",
    "approved",
    "ask",
    "ground",
]
