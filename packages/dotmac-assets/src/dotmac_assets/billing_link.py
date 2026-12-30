"""An asset is sold on an invoice of billing. Runs exactly when assets and
billing both do: it gives billing the account of an asset sale's line, and
assets the draft and what became of it."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_billing import models as billing
from dotmac_billing.asset_sales import ASSET_SALE_ACCOUNT_POINT
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.invoice_draft import (
    DRAFT_BY_DOCUMENT_POINT,
    DraftStatus,
    InvoiceDraft,
    LineFor,
    new_draft,
)
from dotmac_billing.posting_store import carried_by_class
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import FieldErrors, ListContext, SaidRefusal
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_kind import _Links
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.sale import SALE_INVOICE_POINT, SaleFigures, sale_account

_BY = "assets.disposal"


class _Account:
    def account(self, db: Session, tenant_id: UUID) -> UUID | None:
        return sale_account(db, tenant_id)

    def account_to_show(self, db: Session, tenant_id: UUID) -> UUID | None:
        return sale_account(db, tenant_id)


_BUYERS = _Links("billing.account")


class _Invoice:
    def accounts(self, ctx: ListContext) -> Any:
        return _BUYERS(ctx)

    def accounts_named(self, ctx: ListContext, values: Any) -> Any:
        return _BUYERS.named(ctx, values)

    def accounts_find(self, ctx: ListContext, words: str) -> Any:
        return _BUYERS.find(ctx, words)

    def accounts_more(self, ctx: ListContext) -> bool:
        return bool(_BUYERS.more(ctx))

    def rights(self) -> tuple[str, ...]:
        # making the draft goes by the disposal's own right
        return (
            "billing.invoice_draft.read",
            "billing.account.read",
        )

    def currency(self, db: Session, tenant_id: UUID, account_id: UUID) -> str:
        account = billing.BillingAccount
        return db.scalar(
            select(account.currency).where(
                account.tenant_id == tenant_id, account.id == account_id
            )
        )

    def draft(
        self,
        ctx: ListContext,
        *,
        account_id: UUID,
        words: str,
        price: Decimal,
        tax_category: str,
        note: str,
    ) -> UUID:
        line = {
            "what_for": LineFor.ASSET_SALE,
            "description": words,
            "quantity": Decimal(1),
            "price": price,
            "price_includes_tax": False,
            "tax_category": tax_category,
        }
        try:
            return new_draft(
                ctx,
                {"billing_account_id": account_id, "note": note},
                (line,),
                line_ids=(uuid4(),),
                by=_BY,
            )
        except FieldErrors as refused:
            # the boxes are the draft's, not the asker's: the sentence alone
            error = next(iter(refused.errors.values()))
            raise SaidRefusal(error.word.default.format(**error.params)) from None
        except BillingRuleViolation as refused:
            raise SaidRefusal(str(refused)) from None

    def has_draft(self, db: Session, tenant_id: UUID, draft_id: UUID) -> bool:
        draft = db.get(InvoiceDraft, draft_id)
        if draft is None or draft.tenant_id != tenant_id or _withdrawn(draft):
            return False
        if draft.status == DraftStatus.WITHDRAWN:
            return False
        if draft.invoice_id is None:
            return True
        return self.figures(db, tenant_id, draft_id).standing == "issued"

    def open_draft(self, db: Session, tenant_id: UUID, draft_id: UUID) -> bool:
        """A draft still open that its owner can withdraw: where billing has no
        "Withdraw", nobody is sent to press it."""
        draft = db.get(InvoiceDraft, draft_id)
        return (
            draft is not None
            and draft.tenant_id == tenant_id
            and draft.invoice_id is None
            and not _withdrawn(draft)
            and any(
                step.code == "withdraw"
                for step in InvoiceDraft.__kind__.lifecycle.actions
            )
        )

    def figures(
        self, db: Session, tenant_id: UUID, draft_id: UUID
    ) -> SaleFigures | None:
        draft = db.get(InvoiceDraft, draft_id)
        if draft is None or draft.tenant_id != tenant_id or draft.invoice_id is None:
            return None
        return _figures(db, tenant_id, draft.invoice_id)

    def numbered(self, db: Session, tenant_id: UUID, number: str) -> SaleFigures | None:
        document = billing.BillingDocument
        found = db.scalar(
            select(document.id)
            .where(
                document.tenant_id == tenant_id,
                document.document_number == number.strip(),
                document.document_kind != "credit_note",
            )
            .order_by(document.issued_at.desc())
            .limit(1)
        )
        return None if found is None else _figures(db, tenant_id, found)


def _withdrawn(draft: InvoiceDraft) -> bool:
    return str(getattr(draft, "status", "")) == "withdrawn"


def _figures(db: Session, tenant_id: UUID, invoice_id: UUID) -> SaleFigures:
    """An invoice as a sale reads it. Voiding is an event, never a status."""
    document, event = billing.BillingDocument, billing.DocumentEvent
    invoice = db.scalar(
        select(document).where(
            document.tenant_id == tenant_id, document.id == invoice_id
        )
    )
    voided = db.scalar(
        select(event.id)
        .where(
            event.tenant_id == tenant_id,
            event.document_id == invoice.id,
            event.event_kind == "voided",
        )
        .limit(1)
    )
    sold = LineFor.ASSET_SALE.value
    net = carried_by_class(db, tenant_id, invoice.id).get(sold, Decimal(0))
    credited = db.scalar(
        select(document.id)
        .where(
            document.tenant_id == tenant_id,
            document.credits_document_id == invoice.id,
        )
        .limit(1)
    )
    standing = "issued"
    if voided is not None:
        standing = "void"
    elif credited is not None and net <= 0:
        standing = "credited"
    return SaleFigures(invoice.document_number, net, invoice.currency, standing)


module = ModuleManifest(
    code="assets_billing",
    version="0.1.0",
    joins=("assets", "billing"),
    effects=("none",),
    contributions=(
        Contribution(ASSET_SALE_ACCOUNT_POINT, Partner("assets", _Account())),
        Contribution(SALE_INVOICE_POINT, Partner("billing", _Invoice())),
        Contribution(DRAFT_BY_DOCUMENT_POINT, Partner(_BY, "assets.disposal.book")),
    ),
)

__all__ = ["module"]
