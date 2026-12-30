"""The invoice made by hand: its charges, document, number and unused money,
in one save, from evidence worked out before it (`invoice_draft_issue`).

One obligation per line, named by the line, so the same line is never charged
twice. Nothing of billing's checks is relaxed: a line whose quantity and price
do not give its charge exactly is printed as one of that charge, with the
quantity and price in its words.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import goodwill_holds, holds, models, service, write_off
from dotmac_billing.commands import (
    ApplyAvailableCreditCommand,
    ApplyNonCashCredit,
    CreateDraftDocument,
    CreateMultiLineDraftDocument,
    DraftDocumentLine,
    IssueDocument,
    NumberingProvider,
)
from dotmac_billing.contracts import (
    AcceptRatedObligationV1,
    DueDateBasisV1,
    PartyDocumentSnapshotV1,
    PaymentInstructionsSnapshotV1,
    PresentationAssetReferenceV1,
)
from dotmac_billing.earmark_contracts import GetFundingAvailabilityV1
from dotmac_billing.earmarks import get_funding_availability
from dotmac_billing.errors import BillingRuleViolation

SOURCE_KIND = "by_hand"
UNIT = "unit"


@dataclass(frozen=True, slots=True)
class InvoiceDetails:
    """What the paper says besides its lines, from who knows it."""

    seller_snapshot: Any
    customer_snapshot: Any
    payment_instructions: Any
    series_code: str
    timezone: str


@dataclass(frozen=True, slots=True)
class ByHandLine:
    obligation: AcceptRatedObligationV1
    description: str
    quantity: Decimal
    #: Before the discount and without VAT, for one of ``quantity``.
    unit_amount: Any


@dataclass(frozen=True, slots=True)
class IssueByHand:
    billing_account_id: UUID
    draft_id: UUID
    lines: tuple[ByHandLine, ...]
    seller_snapshot: PartyDocumentSnapshotV1
    customer_snapshot: PartyDocumentSnapshotV1
    payment_instructions: PaymentInstructionsSnapshotV1
    timezone: str
    series_code: str
    reference_date: date
    due_at: datetime
    due_date_basis: DueDateBasisV1
    actor_ref: str
    occurred_at: datetime


class _Source:
    def require_obligation_source(self, code: str) -> str:
        if code != SOURCE_KIND:
            raise BillingRuleViolation("source_undeclared", "not a typed charge")
        return "billing"


def _paper(value: IssueByHand) -> dict[str, Any]:
    return {
        "seller_snapshot": value.seller_snapshot,
        "customer_snapshot": value.customer_snapshot,
        "payment_instructions": value.payment_instructions,
        "brand_asset": PresentationAssetReferenceV1.none(),
        "locale": "en",
        "timezone": value.timezone,
        "document_profile_code": "standard",
        "document_profile_version": "1",
        "due_date_basis": value.due_date_basis,
    }


def issue_by_hand(
    db: Session,
    *,
    scope: TenantScope,
    value: IssueByHand,
    numbering: NumberingProvider,
) -> Any:
    """The issued invoice. A closed month, an uncovered prepaid charge or any
    other refusal leaves nothing of it."""
    if not value.lines:
        raise BillingRuleViolation("empty_document", "an invoice has a line")
    sources = _Source()
    for line in value.lines:
        sources.require_obligation_source(line.obligation.source_kind)
    kind = frozenset({SOURCE_KIND})
    obligations = [
        service.accept_rated_obligation(
            db, scope=scope, command=line.obligation, accepted_source_kinds=kind
        )
        for line in value.lines
    ]
    if len(obligations) == 1:
        only = value.lines[0]
        draft = service.create_draft_document(
            db,
            scope=scope,
            command=CreateDraftDocument(
                obligation_id=obligations[0].id,
                description=only.description,
                # one charge, its amount: the one-line form of an invoice
                quantity=Decimal(1),
                unit_code=UNIT,
                **_paper(value),
            ),
        )
    else:
        draft = service.create_multi_line_draft_document(
            db,
            scope=scope,
            command=CreateMultiLineDraftDocument(
                billing_account_id=value.billing_account_id,
                idempotency_key=f"invoice-draft:{value.draft_id}",
                lines=tuple(
                    DraftDocumentLine(
                        row.id,
                        line.description,
                        line.quantity,
                        UNIT,
                        line.unit_amount,
                    )
                    for row, line in zip(obligations, value.lines, strict=True)
                ),
                **_paper(value),
            ),
        )
    if draft.issued_at is None:  # a repeat has taken its money already
        _require_covered(db, scope, draft, value)
    invoice = service.issue_document(
        db,
        scope=scope,
        command=IssueDocument(
            document_id=draft.id,
            series_code=value.series_code,
            reference_date=value.reference_date,
            due_at=value.due_at,
            due_date_basis=value.due_date_basis,
            actor_ref=value.actor_ref,
            correlation_id=f"invoice-draft:{value.draft_id}",
        ),
        numbering=numbering,
    )
    _put_unused_money(db, scope, invoice, value)
    return invoice


def pays_in_advance(
    db: Session, scope: TenantScope, account_id: UUID, *, dated: datetime
) -> bool:
    """Prepaid on the invoice's date, or today: a backdated invoice must not
    leave a customer who now pays in advance with a debt."""
    return any(
        service._is_prepaid(db, scope=scope, account_id=account_id, at=at)
        for at in (dated, datetime.now(UTC))
    )


def as_agreed(value: Decimal, places: int) -> str:
    """A price as it was agreed: never rounded, at least the currency's
    decimals."""
    exponent = value.normalize().as_tuple().exponent
    return f"{value:,.{max(-int(exponent), places)}f}"


def _require_covered(
    db: Session, scope: TenantScope, document: Any, value: IssueByHand
) -> None:
    """A prepaid customer never has a debt: the money that can go on the invoice
    now covers all of it, or nothing is saved. Money set aside and goodwill are
    not counted."""
    if not pays_in_advance(
        db, scope, document.billing_account_id, dated=value.occurred_at
    ):
        return
    plane = service._models(scope)
    account = service._one(
        db, scope=scope, model=plane.account, row_id=document.billing_account_id
    )
    missing = document.grand_total - unused_money(db, scope, account)
    if missing > 0:
        raise BillingRuleViolation(
            "prepaid_not_covered",
            f"{account.currency} {missing:,.{account.minor_units}f} is missing",
        )


@dataclass(frozen=True, slots=True)
class LooseGoodwill:
    grant_id: UUID
    available: Decimal
    occurred_at: datetime


def loose_goodwill(
    db: Session, *, scope: TenantScope, billing_account_id: UUID, currency: str
) -> tuple[LooseGoodwill, ...]:
    """Goodwill left on the account that names no invoice, oldest first. A
    write-off is never one of these."""
    grant = models.NonCashCreditGrant
    granted = models.PostingGroup
    rows = db.execute(
        select(grant, granted.occurred_at)
        .join(
            granted,
            (granted.tenant_id == grant.tenant_id)
            & (granted.id == grant.posting_group_id),
        )
        .where(
            grant.tenant_id == scope.tenant_id,
            grant.billing_account_id == billing_account_id,
            grant.currency == currency,
            grant.restricted_document_id.is_(None),
            grant.category != write_off.WRITE_OFF,
        )
        .order_by(granted.occurred_at, grant.id)
    )
    found = []
    # what is kept for paid charges is not loose; the oldest is what is kept
    kept = goodwill_holds.goodwill_held(db, scope, billing_account_id)
    for row, occurred_at in rows:
        left = service._non_cash_available(db, scope=scope, grant_id=row.id)
        taken = min(max(left, Decimal(0)), kept)
        left, kept = left - taken, kept - taken
        if left > 0:
            found.append(LooseGoodwill(row.id, left, occurred_at))
    return tuple(found)


@dataclass(frozen=True, slots=True)
class SourceGoodwill:
    grant_id: UUID
    billing_account_id: UUID
    unused: Decimal
    on_invoices: Decimal
    currency: str
    minor_units: int


def goodwill_of_source(
    db: Session, *, scope: TenantScope, source_owner: str, source_ref: str
) -> SourceGoodwill | None:
    """What became of the goodwill one source gave, for that source to take it
    back: what is left of it and what is on invoices."""
    grant, effect = models.NonCashCreditGrant, models.NonCashCreditEffect
    row = db.scalar(
        select(grant).where(
            grant.tenant_id == scope.tenant_id,
            grant.source_owner == source_owner,
            grant.source_ref == source_ref,
        )
    )
    if row is None:
        return None
    on_invoices = -sum(
        (
            service.get_non_cash_credit_effect(
                db, scope=scope, effect_id=one
            ).availability_delta.amount
            for one in db.scalars(
                select(effect.id).where(
                    effect.tenant_id == scope.tenant_id,
                    effect.grant_id == row.id,
                    effect.document_id.is_not(None),
                )
            )
        ),
        Decimal(0),
    )
    unused = service._non_cash_available(db, scope=scope, grant_id=row.id)
    if row.restricted_document_id is None and row.category != write_off.WRITE_OFF:
        # what is kept for a paid charge can't be taken back
        unused = min(
            unused,
            sum(
                (
                    one.available
                    for one in loose_goodwill(
                        db,
                        scope=scope,
                        billing_account_id=row.billing_account_id,
                        currency=row.currency,
                    )
                ),
                Decimal(0),
            ),
        )
    return SourceGoodwill(
        row.id,
        row.billing_account_id,
        unused,
        on_invoices,
        row.currency,
        row.minor_units,
    )


def _put_goodwill(
    db: Session, scope: TenantScope, invoice: Any, account: Any, value: IssueByHand
) -> None:
    """Goodwill first, money for what is then still open. Postpaid only."""
    if pays_in_advance(db, scope, account.id, dated=value.occurred_at):
        return
    for one in loose_goodwill(
        db, scope=scope, billing_account_id=account.id, currency=account.currency
    ):
        owing = service._document_outstanding(db, scope=scope, document=invoice)
        if owing <= 0:
            return
        ref = f"invoice-draft:{value.draft_id}:goodwill:{one.grant_id}"
        service.apply_non_cash_credit(
            db,
            scope=scope,
            command=ApplyNonCashCredit(
                scope,
                one.grant_id,
                invoice.id,
                ref,
                "dotmac-billing",
                ref,
                "1",
                value.actor_ref,
                ref,
                max(value.occurred_at, one.occurred_at),
                service._money(
                    min(one.available, owing), account.currency, account.minor_units
                ),
            ),
        )


def unused_money(db: Session, scope: TenantScope, account: Any) -> Decimal:
    """Money on the account that can go on an invoice now."""
    get_funding_availability(  # takes the account lock
        db,
        scope=scope,
        request=GetFundingAvailabilityV1(scope, account.id),
    )
    # money held for something else can't go on this invoice
    free = holds.free_money(db, scope=scope, account_id=account.id)
    position = service.rebuild_receivable_position(
        db,
        scope=scope,
        billing_account_id=account.id,
        currency=account.currency,
        minor_units=account.minor_units,
    )
    return min(free, position.available_credit)


def _put_unused_money(
    db: Session, scope: TenantScope, invoice: Any, value: IssueByHand
) -> None:
    plane = service._models(scope)
    account = service._one(
        db, scope=scope, model=plane.account, row_id=invoice.billing_account_id
    )
    _put_goodwill(db, scope, invoice, account, value)
    # what is still open, so that a repeat puts nothing on twice
    owing = service._document_outstanding(db, scope=scope, document=invoice)
    # money on the account names no invoice: what is expected to be withheld stays
    owing -= service._undischarged_frozen_withholding(
        db, scope=scope, document_id=invoice.id
    )
    amount = min(unused_money(db, scope, account), owing)
    if amount <= 0:
        return
    service.apply_available_credit(
        db,
        scope=scope,
        command=ApplyAvailableCreditCommand(
            billing_account_id=account.id,
            document_id=invoice.id,
            amount=service._money(amount, account.currency, account.minor_units),
            occurred_at=value.occurred_at,
            source_ref=f"invoice-draft:{value.draft_id}:unused",
        ),
    )
