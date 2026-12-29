"""What the approvals screens call: "waiting for me" holds claims, requests and
advances, and voting there votes through the module that owns the item."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_approvals import (
    Ballot,
    Cancellation,
    Completion,
    DecisionAction,
    LowerableLine,
    People,
    ProcessDeclaration,
    RegisteredProcess,
)
from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_expenses import advance_approval, approval, claim_received
from dotmac_expenses.contracts import (
    ApprovedLineAmount,
    NotPermitted,
    PolicyContext,
)
from dotmac_expenses.models import CashAdvance, ExpenseClaim


def _voted(vote_on: str):
    def decide(
        db: Session, _: ProcessDeclaration, ballot: Ballot, people: People
    ) -> object:
        act = getattr(approval, f"vote_on_{vote_on}")
        return act(
            db,
            scope=TenantScope(ballot.tenant_id),
            **{f"{vote_on}_id": UUID(ballot.subject_id)},
            shown=ballot.shown,
            vote=ballot.vote,
            context=PolicyContext(),
            actor_party_id=ballot.actor_id,
            actor_reference=str(ballot.actor_id),
            decided_at=datetime.now(UTC),
            people=people,
            reason=ballot.reason,
            on_behalf_of=ballot.on_behalf_of,
            **(
                {
                    "approved_lines": tuple(
                        ApprovedLineAmount(UUID(x.line_id), x.amount, x.reason)
                        for x in ballot.lowered
                    )
                }
                if ballot.lowered
                else {}
            ),
        )

    return decide


def _completed(noun: str):
    def complete(
        db: Session, _: ProcessDeclaration, task: Completion, people: People
    ) -> object:
        act = getattr(approval, f"complete_{noun}_task")
        return act(
            db,
            scope=TenantScope(task.tenant_id),
            **{f"{noun}_id": UUID(task.subject_id)},
            shown=task.shown,
            position=task.shown.position,
            context=PolicyContext(),
            actor_party_id=task.actor_id,
            actor_reference=str(task.actor_id),
            completed_at=datetime.now(UTC),
            people=people,
            note=task.note,
        )

    return complete


def _cancelled(noun: str):
    def cancel(
        db: Session, _: ProcessDeclaration, request: Cancellation, people: People
    ) -> object:
        if request.managed:
            raise NotPermitted(f"only its own person cancels a {noun}")
        act = getattr(approval, f"cancel_{noun}_approval")
        return act(
            db,
            scope=TenantScope(request.tenant_id),
            **{f"{noun}_id": UUID(request.subject_id)},
            actor_party_id=request.actor_id,
            actor_reference=str(request.actor_id),
            cancelled_at=datetime.now(UTC),
            reason=request.reason,
        )

    return cancel


def _advance_decide(
    db: Session, _: ProcessDeclaration, ballot: Ballot, people: People
) -> object:
    return advance_approval.vote(
        db,
        tenant_id=ballot.tenant_id,
        advance_id=UUID(ballot.subject_id),
        shown=ballot.shown,
        vote=ballot.vote,
        actor=ballot.actor_id,
        people=people,
        reason=ballot.reason,
        on_behalf_of=ballot.on_behalf_of,
    )


def _claim_shown(
    db: Session, tenant_id: UUID, subject_id: str
) -> tuple[tuple[str, str], ...]:
    """The purpose, and any line claimed with both kinds of money beside the
    other one."""
    from dotmac_expenses.cards import side_by_side  # it imports approval

    claim = db.get(ExpenseClaim, UUID(subject_id))
    if claim is None or claim.tenant_id != tenant_id:
        return ()
    missing = claim_received.not_sent_of(db, tenant_id, claim.id)
    return (
        ("Purpose", claim.purpose),
        *((("Receipts", missing),) if missing else ()),
        *side_by_side(db, tenant_id, claim),
    )


def _claim_lines(
    db: Session, tenant_id: UUID, subject_id: str, lock: bool
) -> tuple[LowerableLine, ...]:
    claim = db.get(
        ExpenseClaim,
        UUID(subject_id),
        with_for_update=lock or None,
        populate_existing=lock,
    )
    if claim is None or claim.tenant_id != tenant_id:
        return ()
    return tuple(
        LowerableLine(
            str(line.id),
            line.description or f"Line {number}",
            claim.currency_code,
            line.claimed_amount,
            line.claimed_amount
            if line.approved_amount is None
            else line.approved_amount,
        )
        for number, line in enumerate(claim.lines, start=1)
    )


def _purpose(model: type):
    def explain(
        db: Session, tenant_id: UUID, subject_id: str
    ) -> tuple[tuple[str, str], ...]:
        row = db.get(model, UUID(subject_id))
        if row is None or row.tenant_id != tenant_id:
            return ()
        return (("Purpose", row.purpose),)

    return explain


def _claim_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    claim = db.get(ExpenseClaim, UUID(subject_id))
    if claim is None or claim.tenant_id != tenant_id:
        return None
    if claim.status != "submitted" or claim.approval_run_id != run_id:
        return None
    return approval._digest(claim)


def _advance_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    row = db.get(CashAdvance, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id:
        return None
    if row.status != "submitted" or row.approval_run_id != run_id:
        return None
    return advance_approval._digest(db, row)


PROCESSES = (
    RegisteredProcess(
        approval.CLAIM_PROCESS.code,
        approval.CLAIM_PROCESS,
        _voted("claim"),
        complete=_completed("claim"),
        cancel=_cancelled("claim"),
        explain=_claim_shown,
        record=ExpenseClaim,
        lowerable=_claim_lines,
        votes=tuple(DecisionAction),
        send_back=_voted("claim"),
        stands=_claim_stands,
        watched=((ExpenseClaim, "id"),),
    ),
    RegisteredProcess(
        advance_approval.ADVANCE_PROCESS.code,
        advance_approval.ADVANCE_PROCESS,
        _advance_decide,
        explain=_purpose(CashAdvance),
        record=CashAdvance,
        votes=tuple(DecisionAction),
        send_back=_advance_decide,
        stands=_advance_stands,
        watched=((CashAdvance, "id"),),
    ),
)

__all__ = ["PROCESSES"]
