"""Which "received, not yet billed" account a delivery was booked on.

The one look-up: a return, a supplier credit, a price difference, a receipt
after its bill and an asset's price correction all ask here, so that each
clears the account that was really used and not the one set today.

A delivery keeps its account on its lines. A line that keeps none (accepted
before that was kept) is on the account set today.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import NAMESPACE_OID, UUID, uuid5

from dotmac_inventory.models import StockPostingAccounts
from dotmac_payables import SupplierInvoiceLine, match
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    SupplierReturn,
    SupplierReturnLine,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

_NO_BILL = uuid5(NAMESPACE_OID, "none")


def today(db: Session, tenant_id: UUID) -> UUID | None:
    """The account set now, where stock is booked in a ledger."""
    accounts = db.scalars(
        select(StockPostingAccounts).where(StockPostingAccounts.tenant_id == tenant_id)
    ).first()
    if accounts is None or not accounts.books or not accounts.intake_account:
        return None
    return UUID(accounts.intake_account)


def deliveries(
    db: Session, tenant_id: UUID, order_line: UUID
) -> list[tuple[Decimal, UUID | None]]:
    """(pieces still here, account) of each delivery, in the order bills take
    them; what was sent back is not counted."""
    back = dict(
        db.execute(
            select(
                SupplierReturnLine.receipt_line,
                func.sum(SupplierReturnLine.returned),
            )
            .join(
                SupplierReturn,
                SupplierReturn.id == SupplierReturnLine.supplier_return,
            )
            .where(
                SupplierReturnLine.tenant_id == tenant_id,
                SupplierReturn.status == "sent",
            )
            .group_by(SupplierReturnLine.receipt_line)
        ).all()
    )
    rows = db.scalars(
        select(GoodsReceiptLine)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
        .where(
            GoodsReceiptLine.tenant_id == tenant_id,
            GoodsReceiptLine.order_line == order_line,
            GoodsReceipt.status == "accepted",
        )
        .order_by(GoodsReceipt.received_on, GoodsReceipt.number)
    )
    return [
        (
            Decimal(x.received) - Decimal(x.refused or 0) - Decimal(back.get(x.id, 0)),
            x.intake_account,
        )
        for x in rows
    ]


def parts(
    db: Session, tenant_id: UUID, order_line: UUID, before: Decimal, quantity: Decimal
) -> list[tuple[Decimal, UUID | None]]:
    """(how many, account) for the pieces after the first ``before`` that have
    come in. Pieces still to come are in no part."""
    end, start = before + quantity, Decimal(0)
    out = []
    for count, account in deliveries(db, tenant_id, order_line):
        part = min(start + count, end) - max(start, before)
        if part > 0:
            out.append((part, account))
        start += count
    return out


def billed(db: Session, tenant_id: UUID, order_line: UUID) -> Decimal:
    """How many pieces of the order line bills hold."""
    return match.billed_before(db, tenant_id, order_line, _NO_BILL)


def first_open(db: Session, tenant_id: UUID, order_line: UUID) -> UUID | None:
    """The account of the oldest delivery not yet billed, which the next bill
    clears. None: none was kept."""
    done = billed(db, tenant_id, order_line)
    total, found = Decimal(0), None
    for count, account in deliveries(db, tenant_id, order_line):
        total, found = total + count, account
        if total > done:
            break
    return found


def billed_ahead(
    db: Session, tenant_id: UUID, order_line: UUID, before: Decimal, quantity: Decimal
) -> set[UUID]:
    """The accounts bills that came before these goods were booked on."""
    held = sorted(
        match.held_lines(
            db, tenant_id, SupplierInvoiceLine.order_line_id == order_line
        ),
        key=lambda x: (x.created_at, x.line_number),
    )
    end, start = before + quantity, Decimal(0)
    out = set()
    for line in held:
        if min(start + line.quantity, end) > max(start, before):
            if found := as_account(line.posting_account_ref):
                out.add(found)
        start += line.quantity
    return out


def as_account(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


__all__ = [
    "as_account",
    "billed",
    "billed_ahead",
    "deliveries",
    "first_open",
    "parts",
    "today",
]
