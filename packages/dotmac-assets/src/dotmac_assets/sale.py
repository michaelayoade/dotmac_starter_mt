"""Selling an asset on an invoice. The invoice is billing's: assets asks for its
draft and later reads what was issued, through one partner. Its money goes to
one account, named in the asset settings, and comes off it when the disposal is
booked. Nothing here imports billing (`billing_link`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.booking import account_class, declare_role_account
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.money_checks import MoneyRow, NotHere
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import Asset, AssetBook, AssetDisposal
from dotmac_assets.settings import (
    DISPOSAL_SALE_ACCOUNT,
    DISPOSAL_SALE_TAX,
    values_on,
)

SALE_INVOICE_POINT: Final = "assets.sale_invoice"


@dataclass(frozen=True, slots=True)
class SaleFigures:
    """An invoice a sale may be on: its own draft's, or the typed number's."""

    number: str
    #: What its asset lines still carry after credit notes, before tax.
    net: Decimal
    currency: str
    #: "issued", "void", or "credited": nothing left of the asset lines.
    standing: str


class SaleInvoice(Protocol):
    #: What the buyer is picked from, one call each.
    def accounts(self, ctx: ListContext) -> Any: ...

    def accounts_named(self, ctx: ListContext, values: Any) -> Any: ...

    def accounts_find(self, ctx: ListContext, words: str) -> Any: ...

    def accounts_more(self, ctx: ListContext) -> bool: ...

    def rights(self) -> tuple[str, ...]: ...

    def currency(self, db: Session, tenant_id: UUID, account_id: UUID) -> str: ...

    def draft(
        self,
        ctx: ListContext,
        *,
        account_id: UUID,
        words: str,
        price: Decimal,
        tax_category: str,
        note: str,
    ) -> UUID: ...

    def has_draft(self, db: Session, tenant_id: UUID, draft_id: UUID) -> bool: ...

    def open_draft(self, db: Session, tenant_id: UUID, draft_id: UUID) -> bool: ...

    def figures(
        self, db: Session, tenant_id: UUID, draft_id: UUID
    ) -> SaleFigures | None: ...

    def numbered(
        self, db: Session, tenant_id: UUID, number: str
    ) -> SaleFigures | None: ...


def partner() -> SaleInvoice | None:
    try:
        found = active_contributions(SALE_INVOICE_POINT)
    except ContributionError:
        return None
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def sale_account(db: Session, tenant_id: UUID) -> UUID | None:
    """The one account a sale's invoice books to; None while it isn't set, or is
    no account a sale may pass through. An income account would count the money
    as income before the disposal takes it off."""
    said = resolve(db, DISPOSAL_SALE_ACCOUNT, tenant_id=tenant_id)
    if not said:
        return None
    try:
        account = UUID(said.strip())
    except ValueError:
        return None
    kind = account_class(db, tenant_id, account)
    return account if kind in (None, "ASSET", "LIABILITY") else None


def _whatever_is_sold(
    db: Session, tenant_id: UUID, keys: Mapping[str, str]
) -> UUID | None:
    return sale_account(db, tenant_id)


# a ledger here books billing's asset lines, and lines sent from elsewhere, here
declare_role_account("billing", "asset_sale", _whatever_is_sold)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"assets.disposal.{code}", english)


NO_SALE_ACCOUNT: Final = _word(
    "no_sale_account", "Set the account for asset sales in the asset settings first"
)
NO_PRICE: Final = _word("no_price", "Say the money coming in first")
INVOICE_MADE: Final = _word("invoice_made", "Its invoice draft is already made")
NOT_A_SALE: Final = _word("not_a_sale", "Only an approved sale is invoiced")
NO_VALUES: Final = _word(
    "no_values", "Values are switched off: invoice the sale as an ordinary one"
)
OTHER_CURRENCY: Final = _word(
    "sale_currency", "The buyer is billed in another currency than the asset"
)
WORDS: Final = (
    NO_SALE_ACCOUNT,
    NO_PRICE,
    INVOICE_MADE,
    NOT_A_SALE,
    OTHER_CURRENCY,
    NO_VALUES,
)


class _Accounts:
    """The buyers to pick from, where something bills; else nothing."""

    def __call__(self, ctx: ListContext) -> Any:
        found = partner()
        return () if found is None else found.accounts(ctx)

    def named(self, ctx: ListContext, values: Any) -> Any:
        found = partner()
        return () if found is None else found.accounts_named(ctx, values)

    def find(self, ctx: ListContext, words: str) -> Any:
        found = partner()
        return () if found is None else found.accounts_find(ctx, words)

    def more(self, ctx: ListContext) -> bool:
        found = partner()
        return found is not None and bool(found.accounts_more(ctx))


def _record(db: Session, tenant_id: UUID, record_id: str) -> Any:
    row = db.get(AssetDisposal, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise ActionRefused(NOT_A_SALE)
    db.refresh(row)
    return row


def _invoice(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    billing = partner()
    row = _record(db, tenant_id, record_id)
    if billing is None or row.method != "sale" or str(row.status) != "approved":
        raise ActionRefused(NOT_A_SALE)
    # nothing would take the money off the sale account again
    if not values_on(db, tenant_id):
        raise ActionRefused(NO_VALUES)
    if sale_account(db, tenant_id) is None:
        raise ActionRefused(NO_SALE_ACCOUNT)
    if row.proceeds <= 0:
        raise ActionRefused(NO_PRICE)
    if row.invoice_draft_id and billing.has_draft(db, tenant_id, row.invoice_draft_id):
        raise ActionRefused(INVOICE_MADE)
    buyer = UUID(str(values["buyer_account"]))
    asset = db.get(Asset, row.asset_id)
    book = db.scalar(
        select(AssetBook).where(
            AssetBook.tenant_id == tenant_id,
            AssetBook.asset_id == row.asset_id,
            AssetBook.book_kind_id.is_(None),
        )
    )
    if (
        book is not None
        and billing.currency(db, tenant_id, buyer) != book.currency_code
    ):
        raise ActionRefused(OTHER_CURRENCY)
    row.invoice_draft_id = billing.draft(
        ctx,
        account_id=buyer,
        words=str(values["words"]),
        price=row.proceeds,
        tax_category=str(values["tax_category"]).strip(),
        note=f"Sale of {asset.code} {asset.name}"[:500],
    )
    db.flush()


def _start(ctx: ListContext, record_id: UUID) -> Mapping[str, str]:
    # the kernel refuses an opening that leaves a question out; empty: to choose
    opened = {"buyer_account": "", "words": "", "tax_category": ""}
    row = ctx.db.get(AssetDisposal, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return opened
    asset = ctx.db.get(Asset, row.asset_id)
    return {
        **opened,
        "words": f"Sale of {asset.code} {asset.name}"[:500],
        "tax_category": resolve(ctx.db, DISPOSAL_SALE_TAX, tenant_id=ctx.tenant_id),
    }


def _offered(record: Mapping[str, Any]) -> bool:
    return (
        partner() is not None
        and str(record.get("method")) == "sale"
        and str(record.get("status")) == "approved"
    )


def rights() -> tuple[str, ...]:
    found = partner()
    return () if found is None else found.rights()


MAKE_INVOICE: Final = record_action(
    "make_invoice",
    LocalizedText("assets.disposal.make_invoice", "Make the sale invoice"),
    "assets.disposal.book",
    _invoice,
    ask=(
        ActionField(
            "buyer_account",
            _word("buyer_account", "Bill to"),
            "select",
            required=True,
            options=_Accounts(),
        ),
        ActionField(
            "words",
            _word("sale_words", "On the invoice"),
            required=True,
            max_length=500,
        ),
        ActionField(
            "tax_category",
            _word("sale_tax", "Tax category"),
            required=True,
            max_length=80,
        ),
    ),
    now=_start,
    applies_to=_offered,
    refusals=WORDS,
)


def waiting_rows(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Disposals whose sale account is not as it should be: invoiced and not
    booked (waiting, cancelled or taken back), or booked against an invoice that
    no longer carries the money."""
    billing = partner()
    if billing is None:
        raise NotHere()
    rows = list(
        db.scalars(
            select(AssetDisposal).where(
                AssetDisposal.tenant_id == tenant_id,
                AssetDisposal.invoice_draft_id.is_not(None)
                | AssetDisposal.invoice_ref.is_not(None),
                AssetDisposal.status.in_(
                    ("approved", "booked", "completed", "cancelled", "reversed")
                ),
            )
        )
    )
    booked = [row for row in rows if str(row.status) in ("booked", "completed")]
    # an invoice taken up again by a later disposal is that one's to show
    used = {(row.invoice_ref or "").strip() for row in booked}
    found = []
    for row in rows:
        if row.invoice_draft_id:
            figures = billing.figures(db, tenant_id, row.invoice_draft_id)
        elif row in booked:
            figures = billing.numbered(db, tenant_id, row.invoice_ref)
        else:
            figures = None
        if figures is None:
            continue
        standing = figures.standing == "issued"
        if row in booked:
            off = row.proceeds - (figures.net if standing else Decimal(0))
        else:
            off = figures.net if standing and figures.number not in used else 0
        if off:
            found.append(MoneyRow(str(row.id), row.updated_at, abs(off)))
    return tuple(found)


__all__ = [
    "MAKE_INVOICE",
    "SALE_INVOICE_POINT",
    "WORDS",
    "SaleFigures",
    "SaleInvoice",
    "partner",
    "rights",
    "sale_account",
    "waiting_rows",
]
