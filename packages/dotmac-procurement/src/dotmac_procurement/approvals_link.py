"""Who may approve a purchase request, order, quote or change order is the
organisation's, in approvals, and a vote from the approvals inbox takes the same
road as the page. Runs exactly when procurement and approvals both run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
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
    get_settings,
    record_vote,
    start_run,
    take_clearance,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import ChangeStatus, Refused
from dotmac_procurement.models import (
    BidEvaluation,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseRequisition,
    SourcingEvent,
)
from dotmac_procurement.ports import again, default_approval


@dataclass(frozen=True)
class _Asked:
    """One thing purchasing asks an approval for, and how a no is carried out."""

    model: type
    right: str
    refusal: str
    process: ProcessDeclaration
    #: The action a send-back runs. None: there is no way back, so it is not
    #: offered.
    back: str | None = None


def _asked(
    model: type, code: str, title: str, refusal: str, back: str | None = None
) -> _Asked:
    right = f"procurement.{code}.approve"
    return _Asked(
        model,
        right,
        refusal,
        ProcessDeclaration(
            code=f"procurement.{code}",
            subject_type=f"procurement.{code}",
            facts=(),
            own_people=(),
            commands=(f"procurement.{code}.apply",),
            act_permission=right,
            title=title,
            kind=model.__kind__.code,  # type: ignore[attr-defined]
            default_definition=Definition(
                otherwise=(
                    Step(
                        StepKind.APPROVAL,
                        "Approver",
                        (Who(WhoKind.ROLE, "head_of_finance"),),
                    ),
                )
            ),
        ),
        back,
    )


#: By the word purchasing says (``ports.Approval``).
ASKED = {
    "requisition": _asked(
        PurchaseRequisition,
        "purchase_request",
        "Purchase request",
        "reject",
        "send_back",
    ),
    "purchase_order": _asked(
        PurchaseOrder,
        "purchase_order",
        "Purchase order",
        "send_back",
        "send_back",
    ),
    "award": _asked(
        SourcingEvent,
        "quote_request",
        "Choice of a vendor's quote",
        "send_back",
        "send_back",
    ),
    "change_order": _asked(
        PurchaseOrderChange,
        "purchase_order_change",
        "Change order",
        "refuse",
    ),
}


# The same choice, where it is above the request's estimate or has none: an
# organisation may say who approves that.
ASKED["award_above_estimate"] = replace(
    ASKED["award"],
    process=replace(
        ASKED["award"].process,
        code="procurement.quote_request_above_estimate",
        title="Choice of a quote above the estimate",
    ),
)


class _Approvals:
    def ask(
        self,
        ctx: ListContext,
        subject: str,
        record_id: UUID,
        content: str,
        key: str,
        note: str = "",
    ) -> str:
        process = ASKED[subject].process
        run = start_run(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=process,
            subject_id=str(record_id),
            content_digest=content,
            command=process.commands[0],
            submitted_by=UUID(ctx.actor_id),
            own_people={},
            facts={},
            # sent back and submitted again is asked again
            idempotency_key=f"{subject}:{record_id}:{key}",
            people=KernelPeople(ctx.db, ctx.tenant_id),
            title=f"{process.title}: {note}"[:200] if note else process.title,
        )
        return str(run.id)

    def second_person(self, ctx: ListContext, subject: str) -> bool:
        """Approvals' own setting: own approval off for this process."""
        return not get_settings(
            ctx.db, tenant_id=ctx.tenant_id, declaration=ASKED[subject].process
        ).allow_own_approval

    def approved(
        self,
        ctx: ListContext,
        subject: str,
        record_id: UUID,
        run: str | None,
        content: str,
        key: str,
    ) -> bool:
        """This person's yes; True once the run covers the step."""
        if not run:
            # submitted while there was no Approvals: never "done" for nothing
            raise Refused(f"No approval was asked for this: {again(subject)}.")
        held = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=UUID(run))
        process = ASKED[subject].process
        if held.process_code != process.code:
            process = next(
                x.process for x in ASKED.values() if x.process.code == held.process_code
            )
        if held.state == RunState.OPEN:
            held = record_vote(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=process,
                subject_id=str(record_id),
                shown=Shown(held.id, content, held.current_position or 0),
                actor_id=UUID(ctx.actor_id),
                vote=DecisionAction.APPROVE,
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )
        if held.state != RunState.COMPLETED:
            return False
        take_clearance(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=process,
            run_id=held.id,
            subject_id=str(record_id),
            content_digest=content,
            command=process.commands[0],
            acted_by=UUID(ctx.actor_id),
            act_key=key,
        )
        return True


def _decide(asked: _Asked) -> Any:
    def decide(db: Session, process: Any, ballot: Any, people: Any) -> None:
        """A vote from the approvals inbox: the same road as the page."""
        ctx = ListContext(
            db=db,
            tenant_id=ballot.tenant_id,
            actor=None,
            actor_id=str(ballot.actor_id),
            now=datetime.now(UTC),
            permissions=frozenset({asked.right}),
            audience=STAFF,
        )
        action = "approve"
        if ballot.vote != DecisionAction.APPROVE:
            # the vote ends the run, so its submitter is told and nothing waits
            record_vote(
                db,
                tenant_id=ballot.tenant_id,
                declaration=process,
                subject_id=ballot.subject_id,
                shown=ballot.shown,
                actor_id=ballot.actor_id,
                vote=ballot.vote,
                reason=ballot.reason or None,
                on_behalf_of=ballot.on_behalf_of,
                people=people,
            )
            back = ballot.vote == DecisionAction.SEND_BACK
            action = (asked.back or "") if back else asked.refusal
        carry_out(
            ctx,
            asked.model,
            action,
            UUID(ballot.subject_id),
            key=Key("form", f"vote:{ballot.shown.run_id}:{ballot.actor_id}"),
            reason=ballot.reason or "",
        )

    return decide


def _waits(row: Any, tenant_id: UUID, states: tuple[str, ...]) -> bool:
    return row is not None and row.tenant_id == tenant_id and row.status in states


def _requisition_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    row = db.get(PurchaseRequisition, UUID(subject_id))
    if not _waits(row, tenant_id, ("submitted", "budget_verified")):
        return None
    if row.approval_decision_ref != str(run_id):
        return None
    return f"sha256:{row.content_sha256}"


def _order_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    row = db.get(PurchaseOrder, UUID(subject_id))
    if not _waits(row, tenant_id, ("pending_approval",)):
        return None
    if row.approval_decision_ref != str(run_id):
        return None
    return f"sha256:{row.content_sha256}"


def _award_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    if not _waits(db.get(SourcingEvent, UUID(subject_id)), tenant_id, ("evaluated",)):
        return None
    chosen = db.scalar(
        select(BidEvaluation).where(
            BidEvaluation.tenant_id == tenant_id,
            BidEvaluation.event_id == UUID(subject_id),
            # a round set aside chose nobody
            BidEvaluation.set_aside_at.is_(None),
        )
    )
    if chosen is None or chosen.approval_decision_ref != str(run_id):
        return None
    return str(chosen.content_sha256)


def _change_stands(
    db: Session, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    from dotmac_procurement.changes import _content

    row = db.get(PurchaseOrderChange, UUID(subject_id))
    if not _waits(row, tenant_id, (ChangeStatus.WAITING,)):
        return None
    if row.approval_run != str(run_id):
        return None
    ctx = SimpleNamespace(db=db, tenant_id=tenant_id)
    return _content(ctx, row.id)  # type: ignore[arg-type]


_STANDS = {
    PurchaseRequisition: _requisition_stands,
    PurchaseOrder: _order_stands,
    SourcingEvent: _award_stands,
    PurchaseOrderChange: _change_stands,
}


default_approval(_Approvals())

module = ModuleManifest(
    code="procurement_approvals",
    version="0.1.0",
    joins=("procurement", "approvals"),
    effects=("none",),
    contributions=tuple(
        Contribution(
            "approvals.processes",
            RegisteredProcess(
                code=asked.process.code,
                declaration=asked.process,
                decide=_decide(asked),
                votes=tuple(
                    vote
                    for vote in DecisionAction
                    if asked.back or vote != DecisionAction.SEND_BACK
                ),
                send_back=_decide(asked) if asked.back else None,
                stands=_STANDS[asked.model],
                watched=((asked.model, "id"),),
            ),
        )
        for asked in ASKED.values()
    ),
)

__all__ = ["ASKED", "module"]
