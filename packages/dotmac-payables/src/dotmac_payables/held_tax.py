"""Tax of booked bills that waits on a deferral account, line by line, for the
tax register's page (``tax.held_purchase_tax``). Only what is not released yet:
a release is in the register and in a return's figures. What a credit note took
back is off, and what was released before the bill was brought over (the old
system's returns had it)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.money import Money, currency
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import service
from dotmac_payables.contracts import InvoiceStatus
from dotmac_payables.models import SupplierInvoice, SupplierInvoiceLine
from dotmac_payables.tax_on_bills import split_part
from dotmac_payables.with_tax import HeldLine


def shared_out(lines: Sequence[Any], unclaimed: Decimal) -> list[tuple[Any, Decimal]]:
    """What of one deferral account no return holds, line by line: what is off
    comes off the first lines first."""
    over = sum((x.tax_amount for x in lines), Decimal(0)) - unclaimed
    out = []
    for line in lines:
        gone = min(max(over, Decimal(0)), line.tax_amount)
        over -= gone
        if line.tax_amount > gone:
            out.append((line, line.tax_amount - gone))
    return out


def held_by_line(
    lines: Sequence[Any], position: Any, waiting: Decimal, code: str
) -> list[tuple[Any, Decimal, Decimal]]:
    """``(line, weight, held)``: of ``waiting``, what each of the account's held
    lines holds. What a credit note took off before release, and what was
    released before the bill was brought over, come off the first lines; a
    release comes off all of them by their share, ``weight``."""
    out = shared_out(
        lines,
        position.deferred - position.credited - position.released_before_admission,
    )
    if not out:
        return []
    held = split_part(waiting, [weight for _, weight in out], code)
    return [
        (line, weight, part) for (line, weight), part in zip(out, held, strict=True)
    ]


class HeldPurchaseTax:
    def held(self, db: Session, tenant_id: UUID) -> Sequence[HeldLine]:
        accounts = list(service._deferral_policies(db, tenant_id))
        if not accounts:
            return []
        invoices = db.scalars(
            select(SupplierInvoice)
            .where(
                SupplierInvoice.tenant_id == tenant_id,
                SupplierInvoice.status == InvoiceStatus.APPROVED,
                SupplierInvoice.id.in_(
                    select(SupplierInvoiceLine.invoice_id).where(
                        SupplierInvoiceLine.tenant_id == tenant_id,
                        SupplierInvoiceLine.tax_account_ref.in_(accounts),
                        SupplierInvoiceLine.tax_amount > 0,
                        SupplierInvoiceLine.deductible_tax.is_(None),
                    )
                ),
            )
            .order_by(SupplierInvoice.invoice_date, SupplierInvoice.number)
        ).all()
        out: list[HeldLine] = []
        for invoice in invoices:
            money = currency(invoice.currency_code)
            lines = service._invoice_lines(db, tenant_id, invoice.id)
            for position in service.invoice_deferred_tax_position(
                db, tenant_id, invoice.id
            ):
                of = [
                    x
                    for x in lines
                    if x.tax_account_ref == position.deferral_account_ref
                    and x.deductible_tax is None
                ]
                for line, _, tax in held_by_line(
                    of, position, position.remaining, invoice.currency_code
                ):
                    # a line that named no tax cannot be shown under one
                    if not tax or line.tax_code_id is None:
                        continue
                    out.append(
                        HeldLine(
                            source_ref=f"payables.supplier_bill_line:{line.id}",
                            day=invoice.invoice_date,
                            tax_code_id=line.tax_code_id,
                            counterparty_ref=invoice.supplier_ref,
                            base=Money.of(line.line_amount, money),
                            tax=Money.of(tax, money),
                        )
                    )
        return out


__all__ = ["HeldPurchaseTax", "held_by_line", "shared_out"]
