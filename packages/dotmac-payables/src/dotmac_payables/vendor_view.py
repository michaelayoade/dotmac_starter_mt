"""What a vendor reads of their own bill: its amount and whether it is paid.

Answered for rows already narrowed to the reader's own vendor."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_payables.models import PaymentObligation, SupplierInvoice
from dotmac_payables.records import SupplierBill, SupplierBillLine

_CENT = Decimal("0.01")


def _invoices(
    db: Session, tenant_id: UUID, ids: list[UUID]
) -> dict[UUID, SupplierInvoice]:
    named = {f"supplier_bill:{x}": x for x in ids}
    return {
        named[str(row.procurement_ref)]: row
        for row in db.scalars(
            select(SupplierInvoice).where(
                SupplierInvoice.tenant_id == tenant_id,
                SupplierInvoice.procurement_ref.in_(named),
            )
        )
    }


def amount_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    ids = list(ids)
    booked = _invoices(db, scope.tenant_id, ids)
    out = {
        key: f"{row.currency_code} {row.total_amount:,.2f}"
        for key, row in booked.items()
    }
    # not booked yet: what its lines come to
    typed: dict[UUID, tuple[str, Decimal]] = {}
    for bill, unit, billed, price, tax in db.execute(
        select(
            SupplierBill.id,
            SupplierBill.currency_code,
            SupplierBillLine.billed,
            SupplierBillLine.unit_price,
            SupplierBillLine.tax,
        )
        .join(SupplierBillLine, SupplierBillLine.bill == SupplierBill.id)
        .where(
            SupplierBill.tenant_id == scope.tenant_id,
            SupplierBillLine.tenant_id == scope.tenant_id,
            SupplierBill.id.in_([x for x in ids if x not in booked]),
        )
    ):
        line = Decimal(billed or 0) * Decimal(price or 0) + Decimal(tax or 0)
        held = typed.get(bill, (unit, Decimal(0)))[1]
        typed[bill] = (unit, held + line)
    out.update(
        (key, f"{unit} {total.quantize(_CENT):,.2f}")
        for key, (unit, total) in typed.items()
    )
    return out


def paid_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, str]:
    ids = list(ids)
    booked = _invoices(db, scope.tenant_id, ids)
    owed = {
        invoice: (Decimal(first), Decimal(left))
        for invoice, first, left in db.execute(
            select(
                PaymentObligation.invoice_id,
                func.sum(PaymentObligation.original_amount),
                func.sum(PaymentObligation.outstanding_amount),
            )
            .where(
                PaymentObligation.tenant_id == scope.tenant_id,
                PaymentObligation.invoice_id.in_([x.id for x in booked.values()]),
            )
            .group_by(PaymentObligation.invoice_id)
        )
    }
    out = {}
    for key in ids:
        invoice = booked.get(key)
        if invoice is None or invoice.id not in owed:
            out[key] = "Not yet booked"
        elif invoice.reversed_at is not None:
            out[key] = "Taken back"
        else:
            first, left = owed[invoice.id]
            out[key] = (
                "Paid" if not left else "Not paid" if left >= first else "In part"
            )
    return out


__all__ = ["amount_column", "paid_column"]
