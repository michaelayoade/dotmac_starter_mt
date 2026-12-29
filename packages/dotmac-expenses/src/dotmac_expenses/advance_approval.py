"""A cash advance is approved by the organisation's approval process, like a
claim, with the same settings, and the chain it publishes."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_approvals import (
    SUBMITTER,
    DecisionAction,
    Fact,
    FactKind,
    People,
    ProcessDeclaration,
    RunState,
    RunView,
    Shown,
    cancel_run,
    record_vote,
    start_run,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.money import Money, currency
from dotmac_kernel.semantic_encoding import digest_of, encode_fields
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import leaver_returns, second, steps
from dotmac_expenses.approval import _DEFAULT, _SETTINGS
from dotmac_expenses.contracts import (
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
)
from dotmac_expenses.models import AdvanceKind, CashAdvance, PayeeAccount

ADVANCE_PROCESS_CODE = "expense.advance"
ADVANCE_APPROVE_PERMISSION = "expenses.advances.approve"

ADVANCE_PROCESS = ProcessDeclaration(
    own_money=True,
    record="cash_advance",
    code=ADVANCE_PROCESS_CODE,
    subject_type="expense.advance",
    facts=(
        Fact("amount", FactKind.AMOUNT),
        Fact("approver_chosen", FactKind.YES_NO),
        Fact(second.FACT, FactKind.YES_NO),
    ),
    own_people=("person", SUBMITTER),
    commands=("expense.advance.approve",),
    act_permission=ADVANCE_APPROVE_PERMISSION,
    chosen_people=("approver",),
    limited_fact="amount",
    title="Cash advance",
    link="/expenses/advances/{subject_id}",
    default_definition=_DEFAULT,
    default_settings=_SETTINGS,
    waits_when_nobody=True,
)


def _locked(db: Session, tenant_id: UUID, advance_id: UUID) -> CashAdvance:
    row = db.scalar(
        select(CashAdvance)
        .where(CashAdvance.tenant_id == tenant_id, CashAdvance.id == advance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFound("cash advance not found")
    return row


def _digest(db: Session, row: CashAdvance) -> str:
    """What the approver decides, where it is paid included."""
    payee = db.scalar(
        select(PayeeAccount).where(
            PayeeAccount.tenant_id == row.tenant_id,
            PayeeAccount.document_id == row.id,
        )
    )
    held = None if payee is None else payee.account_secret_sealed
    content = encode_fields(
        [
            ("id", str(row.id)),
            ("person", str(row.person_party_id)),
            ("purpose", row.purpose),
            ("currency", row.currency_code),
            ("amount", f"{row.amount:.6f}"),
            ("bank", "" if payee is None else payee.bank_code),
            ("name", "" if payee is None else payee.account_name),
            ("account", "" if held is None else held.stored),
        ]
    )
    return f"sha256:{digest_of('expenses.advance-approval.v1', content)[-64:]}"


def _apply(db: Session, row: CashAdvance, run: RunView, actor: UUID) -> None:
    if row.kind == AdvanceKind.PRIVATE_CARD.value:
        _apply_private(db, row, run, actor)
        return
    steps.run(
        db,
        row.tenant_id,
        [
            steps.Step(
                row,
                "approved",
                "advance_approved",
                ADVANCE_APPROVE_PERMISSION,
                {
                    # nobody lowered it: what was asked
                    "approved_amount": row.amount
                    if row.approved_amount is None
                    else row.approved_amount,
                    "approved_by_id": actor,
                },
                steps.Proof(
                    run.id, lambda: _digest(db, row), ADVANCE_PROCESS.commands[0]
                ),
            )
        ],
    )


def _apply_private(db: Session, row: CashAdvance, run: RunView, actor: UUID) -> None:
    """Private spending somebody else said: nothing is paid out, so approval is
    the moment it is owed back."""
    from dotmac_expenses.cards import approved_private

    status, fields, booking = approved_private(db, row, actor)
    steps.run(
        db,
        row.tenant_id,
        [
            steps.Step(
                row,
                status,
                "advance_paid_out",
                ADVANCE_APPROVE_PERMISSION,
                fields,
                steps.Proof(
                    run.id, lambda: _digest(db, row), ADVANCE_PROCESS.commands[0]
                ),
            )
        ],
        then=booking,
    )


def submit(
    db: Session,
    *,
    tenant_id: UUID,
    advance_id: UUID,
    actor: UUID,
    people: People,
    chosen_people: Mapping[str, UUID] | None = None,
) -> CashAdvance:
    row = _locked(db, tenant_id, advance_id)
    if actor not in (row.person_party_id, row.requested_by_id):
        raise NotPermitted("only its own person submits an advance")
    if row.status != "draft":
        raise InvalidLifecycle("only a draft is submitted")
    chosen = dict(chosen_people or {})
    steps.run(
        db,
        tenant_id,
        [
            steps.Step(
                row,
                "submitted",
                "advance_submitted",
                "expenses.claims.submit",
                {"decision_reason": None},
                own=(CashAdvance, "submit"),
            )
        ],
    )
    today = company_day(db, tenant_id, datetime.now(UTC))
    private = row.kind == AdvanceKind.PRIVATE_CARD.value
    two = second.needed(
        db, tenant_id, row.amount, row.currency_code, today, card=private
    )
    run = start_run(
        db,
        tenant_id=tenant_id,
        declaration=ADVANCE_PROCESS,
        subject_id=str(row.id),
        content_digest=_digest(db, row),
        command=ADVANCE_PROCESS.commands[0],
        submitted_by=actor,
        own_people={"person": row.person_party_id},
        facts={
            "amount": Money.of(row.amount, currency(row.currency_code)),
            "approver_chosen": "approver" in chosen,
            second.FACT: two,
        },
        # one handed in again after a send-back is asked from the start
        idempotency_key=":".join(
            ["expenses.advance", str(row.id)]
            + ([str(row.approval_run_id)] if row.approval_run_id else [])
        ),
        people=people,
        line_manager_of=row.person_party_id,
        chosen_people=chosen,
        title=row.reference,
    )
    second.check_sent(run, two, "advance")
    if private and run.state == RunState.COMPLETED:
        raise InvalidLifecycle(
            "a private debt somebody else says needs approvers: publish a "
            "process that asks them, or its holder says it themself"
        )
    row.approval_run_id = run.id
    db.flush()
    if run.state == RunState.COMPLETED:  # the process asks nobody
        _apply(db, row, run, actor)
    return row


def _lower(row: CashAdvance, amount: Decimal, reason: str) -> None:
    allowed = row.amount if row.approved_amount is None else row.approved_amount
    places = Decimal(1).scaleb(-currency(row.currency_code).minor_units)
    if not amount.is_finite() or amount != amount.quantize(places):
        raise InvalidCommand("give an amount of money")
    if amount > allowed:
        raise InvalidCommand(f"not more than {allowed} can be approved")
    if amount <= 0:
        raise InvalidCommand("to approve nothing, reject it")
    if amount == allowed:
        return
    if not reason.strip():
        raise InvalidCommand("say why it is lowered")
    row.approved_amount, row.lowered_reason = amount, reason.strip()[:500]


def vote(
    db: Session,
    *,
    tenant_id: UUID,
    advance_id: UUID,
    shown: Shown,
    vote: DecisionAction,
    actor: UUID,
    people: People,
    reason: str | None = None,
    on_behalf_of: UUID | None = None,
    approved: Decimal | None = None,
    lowered_reason: str = "",
) -> RunView:
    """Approve, reject or send back; the last vote applies it. An approver may
    allow less than asked, never more than an earlier one allowed."""
    run = record_vote(
        db,
        tenant_id=tenant_id,
        declaration=ADVANCE_PROCESS,
        subject_id=str(advance_id),
        shown=shown,
        actor_id=actor,
        vote=vote,
        people=people,
        reason=reason,
        on_behalf_of=on_behalf_of,
    )
    row = _locked(db, tenant_id, advance_id)
    if row.status != "submitted" or row.approval_run_id != run.id:
        raise InvalidLifecycle("this advance is no longer waiting on that approval")
    if _digest(db, row) != run.content_digest:
        raise InvalidLifecycle("the advance changed after it was submitted")
    if vote == DecisionAction.APPROVE:
        second.check_vote(
            run,
            second.asked_at_hand_in(db, tenant_id, run.id),
            owner=row.person_party_id,
            actor=actor,
            on_behalf_of=on_behalf_of,
            noun="advance",
            said_by=(row.requested_by_id,)
            if row.kind == AdvanceKind.PRIVATE_CARD.value
            else (),
        )
    if approved is not None:
        if row.kind == AdvanceKind.PRIVATE_CARD.value and approved != row.amount:
            raise InvalidCommand("approve what was said or reject it")
        if vote != DecisionAction.APPROVE:
            raise InvalidCommand("an amount is lowered when approving")
        _lower(row, approved, lowered_reason)
        db.flush()
    if run.state == RunState.REJECTED:
        freed: list[steps.Step] = []
        if row.kind == AdvanceKind.PRIVATE_CARD.value:
            from dotmac_expenses.cards import release_advance

            freed = release_advance(db, row)
        steps.run(
            db,
            tenant_id,
            [
                steps.Step(
                    row,
                    "rejected",
                    "advance_rejected",
                    ADVANCE_APPROVE_PERMISSION,
                    {
                        "approved_amount": None,
                        "lowered_reason": None,
                        "decision_reason": reason,
                    },
                    steps.Proof(
                        run.id,
                        lambda: _digest(db, row),
                        ADVANCE_PROCESS.commands[0],
                        refused="rejected",
                    ),
                ),
                *freed,
            ],
        )
    elif run.state == RunState.SENT_BACK:
        steps.run(
            db,
            tenant_id,
            [
                steps.Step(
                    row,
                    "draft",
                    "advance_returned",
                    ADVANCE_APPROVE_PERMISSION,
                    {
                        "approved_amount": None,
                        "lowered_reason": None,
                        "decision_reason": reason,
                    },
                    steps.Proof(
                        run.id,
                        lambda: _digest(db, row),
                        ADVANCE_PROCESS.commands[0],
                        refused="sent_back",
                    ),
                )
            ],
        )
        leaver_returns.returned(
            db,
            tenant_id,
            leaver_returns.ADVANCE,
            row.person_party_id,
            row.id,
            row.reference,
            f"{run.id}",
            datetime.now(UTC),
        )
    elif run.state == RunState.COMPLETED:
        _apply(db, row, run, actor)
    return run


def withdraw(
    db: Session, *, tenant_id: UUID, advance_id: UUID, actor: UUID, reason: str
) -> None:
    """End the open approval of a submitted advance; its submitter only."""
    row = _locked(db, tenant_id, advance_id)
    if row.approval_run_id is not None:
        cancel_run(
            db,
            tenant_id=tenant_id,
            run_id=row.approval_run_id,
            cancelled_by=actor,
            reason=reason,
        )


__all__ = [
    "ADVANCE_APPROVE_PERMISSION",
    "ADVANCE_PROCESS",
    "submit",
    "vote",
    "withdraw",
]
