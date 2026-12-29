"""The link between billing and approvals: who may approve a typed invoice or
credit note is the organisation's, there, and nobody approves their own unless
it allows that there. Runs exactly when billing and approvals both run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_approvals import (
    PROCESS_POINT,
    ApprovalError,
    DecisionAction,
    Definition,
    KernelPeople,
    ProcessDeclaration,
    ProcessSettings,
    RegisteredProcess,
    RunState,
    SelfApprovalRefused,
    Shown,
    Step,
    StepKind,
    Who,
    WhoKind,
    cancel_for_ended_subject,
    cancel_run,
    get_run,
    record_vote,
    start_run,
    take_clearance,
)
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select

from dotmac_billing import approval, models
from dotmac_billing.approval import ApprovalAsk
from dotmac_billing.declared import APPROVALS_POINT


def _process(
    code: str, subject: str, permission: str, title: str, kind: str, role: str
) -> Any:
    return ProcessDeclaration(
        code=code,
        subject_type=subject,
        facts=(),
        own_people=(),
        commands=(f"{code}.act",),
        act_permission=permission,
        title=title,
        kind=kind,
        default_definition=Definition(
            otherwise=(Step(StepKind.APPROVAL, "Approver", (Who(WhoKind.ROLE, role),)),)
        ),
        # nobody approves their own unless the organisation says so
        default_settings=ProcessSettings(allow_own_approval=False),
    )


PROCESS: Final = {
    approval.INVOICE: _process(
        "billing.typed_invoice",
        "billing.invoice_draft",
        "billing.invoice.issue",
        "Typed invoice",
        "invoice_draft",
        "accountant",
    ),
    approval.CREDIT: _process(
        "billing.typed_credit_note",
        "billing.invoice",
        "billing.invoice.credit",
        "Credit, void, goodwill or write-off",
        "billing_invoice",
        "head_of_finance",
    ),
}


def _asks(ctx: ListContext, what: str, subject_id: str) -> list[ApprovalAsk]:
    return list(
        ctx.db.scalars(
            select(ApprovalAsk)
            .where(
                ApprovalAsk.tenant_id == ctx.tenant_id,
                ApprovalAsk.what == what,
                ApprovalAsk.subject_id == subject_id,
            )
            .order_by(ApprovalAsk.asked_at.desc())
        )
    )


def _run(ctx: ListContext, ask: ApprovalAsk) -> Any:
    return get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=ask.run_id)


def _latest(ctx: ListContext, what: str, subject_id: str, digest: str) -> Any:
    for ask in _asks(ctx, what, subject_id):
        if ask.content_digest == digest:
            return _run(ctx, ask)
    return None


def _unused(run: Any) -> bool:
    return run.state == RunState.OPEN or (
        run.state == RunState.COMPLETED and run.acted_at is None
    )


class BillingApprovals:
    def submit(
        self,
        ctx: ListContext,
        what: str,
        subject_id: str,
        digest: str,
        title: str,
    ) -> None:
        """Ask once for this content. An unused request for other content of the
        same thing is withdrawn, by the one who made it."""
        before = _latest(ctx, what, subject_id, digest)
        if before is not None:
            if _unused(before):
                return
            if before.state == RunState.REJECTED:
                raise ActionRefused(approval.TURNED_DOWN)
        actor = UUID(str(ctx.actor_id))
        process = PROCESS[what]
        try:
            for ask in _asks(ctx, what, subject_id):
                run = _run(ctx, ask)
                if not _unused(run):
                    continue
                if run.submitted_by != actor:
                    raise ActionRefused(approval.NOT_YOURS)
                cancel_run(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    run_id=run.id,
                    cancelled_by=actor,
                    reason="Changed and asked again",
                )
            run = start_run(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=process,
                subject_id=subject_id,
                content_digest=digest,
                command=process.commands[0],
                submitted_by=actor,
                own_people={},
                facts={},
                idempotency_key=(
                    f"{process.code}:{subject_id}:{digest}:"
                    f"{'' if before is None else before.id}"
                ),
                people=KernelPeople(ctx.db, ctx.tenant_id),
                title=title,
            )
        except ApprovalError:
            raise ActionRefused(approval.CANNOT_ASK) from None
        ctx.db.add(
            ApprovalAsk(
                tenant_id=ctx.tenant_id,
                what=what,
                subject_id=subject_id,
                content_digest=digest,
                run_id=run.id,
                asked_at=ctx.now,
            )
        )
        ctx.db.flush()

    def end(self, ctx: ListContext, what: str, subject_id: str, reason: str) -> None:
        """The thing asked about has ended: its open or unused requests end with
        it, whoever asked."""
        for ask in _asks(ctx, what, subject_id):
            run = _run(ctx, ask)
            if not _unused(run):
                continue
            cancel_for_ended_subject(
                ctx.db,
                tenant_id=ctx.tenant_id,
                run_id=run.id,
                ended_by=UUID(str(ctx.actor_id)),
                reason=reason,
            )

    def approve(
        self, ctx: ListContext, what: str, subject_id: str, digest: str
    ) -> None:
        run = _latest(ctx, what, subject_id, digest)
        if run is None:
            raise ActionRefused(approval.NOT_ASKED)
        if run.state == RunState.COMPLETED:
            raise ActionRefused(approval.DONE)
        if run.state == RunState.CANCELLED:  # the draft changed: nothing is asked
            raise ActionRefused(approval.NOT_ASKED)
        if run.state != RunState.OPEN:
            raise ActionRefused(approval.TURNED_DOWN)
        try:
            record_vote(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=PROCESS[what],
                subject_id=subject_id,
                shown=Shown(run.id, digest, run.current_position or 0),
                actor_id=UUID(str(ctx.actor_id)),
                vote=DecisionAction.APPROVE,
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )
        except SelfApprovalRefused:
            raise ActionRefused(approval.OWN) from None
        except ApprovalError:
            raise ActionRefused(approval.NOT_ALLOWED) from None

    def cleared(
        self, ctx: ListContext, what: str, subject_id: str, digest: str
    ) -> None:
        run = _latest(ctx, what, subject_id, digest)
        if run is None:
            raise ActionRefused(approval.NOT_ASKED)
        if run.state == RunState.OPEN:
            raise ActionRefused(approval.WAITING)
        if run.state == RunState.CANCELLED:
            raise ActionRefused(approval.NOT_ASKED)
        if run.state != RunState.COMPLETED:
            raise ActionRefused(approval.TURNED_DOWN)
        process = PROCESS[what]
        try:
            take_clearance(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=process,
                run_id=run.id,
                subject_id=subject_id,
                content_digest=digest,
                command=process.commands[0],
                acted_by=UUID(str(ctx.actor_id)),
                act_key=f"{process.code}:{run.id}",
            )
        except ApprovalError:
            raise ActionRefused(approval.NOT_ASKED) from None


def _newest(db: Any, tenant_id: UUID, what: str, subject_id: str) -> Any:
    return db.scalars(
        select(ApprovalAsk)
        .where(
            ApprovalAsk.tenant_id == tenant_id,
            ApprovalAsk.what == what,
            ApprovalAsk.subject_id == subject_id,
        )
        .order_by(ApprovalAsk.asked_at.desc())
        .limit(1)
    ).first()


def _invoice_stands(
    db: Any, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    """The draft as it is now, while it is a draft and this is what was asked."""
    from dotmac_billing.invoice_draft import InvoiceDraft, asked_content

    draft = db.get(InvoiceDraft, UUID(subject_id))
    if draft is None or draft.tenant_id != tenant_id or draft.status != "draft":
        return None
    ask = _newest(db, tenant_id, approval.INVOICE, subject_id)
    if ask is None or ask.run_id != run_id:
        return None
    ctx = SimpleNamespace(db=db, tenant_id=tenant_id, now=datetime.now(UTC))
    return asked_content(ctx, draft.id)[0]  # type: ignore[arg-type]


def _credit_stands(
    db: Any, tenant_id: UUID, subject_id: str, run_id: UUID
) -> str | None:
    """A credit note, void, goodwill or write-off is asked for exactly the
    figures said then: it stands while it is the newest asked of an invoice
    that is not voided. Using it is bound to those figures."""
    event = models.DocumentEvent
    voided = db.scalar(
        select(event.id)
        .where(
            event.tenant_id == tenant_id,
            event.document_id == UUID(subject_id),
            event.event_kind == "voided",
        )
        .limit(1)
    )
    ask = _newest(db, tenant_id, approval.CREDIT, subject_id)
    if voided is not None or ask is None or ask.run_id != run_id:
        return None
    return str(ask.content_digest)


def _stands(what: str) -> dict[str, Any]:
    """What each process says of its record (`RegisteredProcess`)."""
    if what == approval.CREDIT:
        return {
            "stands": _credit_stands,
            "watched": ((models.DocumentEvent, "document_id"),),
        }
    from dotmac_billing.invoice_draft import InvoiceDraft, InvoiceDraftLine

    return {
        "stands": _invoice_stands,
        "watched": ((InvoiceDraft, "id"), (InvoiceDraftLine, "draft_id")),
        "ends_on_change": True,
    }


def _decide(process: Any) -> Any:
    """A vote from the approvals inbox is recorded; issuing or crediting stays
    with the person who does it."""

    def decide(db: Any, _: Any, ballot: Any, people: Any) -> None:
        record_vote(
            db,
            tenant_id=ballot.tenant_id,
            declaration=process,
            subject_id=ballot.subject_id,
            shown=ballot.shown,
            actor_id=ballot.actor_id,
            vote=ballot.vote,
            reason=ballot.reason or None,
            people=people,
        )

    return decide


module = ModuleManifest(
    code="billing_approvals",
    version="0.1.0",
    joins=("billing", "approvals"),
    effects=("none",),
    contributions=(
        Contribution(APPROVALS_POINT, Partner("approvals", BillingApprovals())),
        *(
            Contribution(
                PROCESS_POINT,
                RegisteredProcess(
                    code=p.code,
                    declaration=p,
                    decide=_decide(p),
                    # the run ends sent back; asking again starts a new one
                    votes=tuple(DecisionAction),
                    send_back=_decide(p),
                    **_stands(what),
                ),
            )
            for what, p in PROCESS.items()
        ),
    ),
)

__all__ = ["module"]
