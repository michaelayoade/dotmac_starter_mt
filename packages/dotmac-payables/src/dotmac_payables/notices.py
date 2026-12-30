"""The supplier is sent what was paid, where the company switched that on.

An application with the templates module composes ``module_with_notices`` in
place of ``module``. Sent when a payment is marked paid, by the messages road.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.record_actions import after_action
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy import select

from dotmac_payables import match
from dotmac_payables.manifest import module
from dotmac_payables.models import SupplierPayment
from dotmac_payables.records import (
    SupplierBill,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
)

SUPPLIER_PAID: Final = NoticeType(
    code="payables.supplier_paid",
    label="A payment to a supplier",
    variables=(
        "number",
        "amount",
        "withheld",
        "currency",
        "date",
        "reference",
        "bills",
    ),
    audiences=("recipient",),
    outside=("recipient",),
    sample={
        "number": "SPAY-1",
        "amount": "95.00",
        "withheld": "5.00",
        "currency": "NGN",
        "date": "2027-01-05",
        "reference": "TRF-1",
        "bills": "INV-7",
    },
)
TEXT: Final = MessageText(
    SUPPLIER_PAID.code,
    "Payment {number}",
    "We paid {currency} {amount} on {date}, reference {reference}, "
    "for your bills: {bills}. Tax kept back for the tax office: "
    "{currency} {withheld}.",
)


def _tell(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is not SupplierPaymentSheet or code != "pay":
        return
    if not resolve(ctx.db, match.TELL_SUPPLIER, tenant_id=ctx.tenant_id):
        return
    sheet = ctx.db.get(SupplierPaymentSheet, record_id)
    if sheet is None:
        return
    # what the bank was sent, and what was kept back: not the bills' total
    payment = ctx.db.get(SupplierPayment, UUID(sheet.payment or ""))
    if payment is None or payment.tenant_id != ctx.tenant_id:
        return
    paid = ctx.db.execute(
        select(SupplierBill.supplier_number)
        .join(SupplierBill, SupplierBill.id == SupplierPaymentSheetLine.bill)
        .where(
            SupplierPaymentSheetLine.tenant_id == ctx.tenant_id,
            SupplierPaymentSheetLine.sheet == sheet.id,
        )
        .order_by(SupplierPaymentSheetLine.line)
    ).all()
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        SUPPLIER_PAID,
        key=f"{SUPPLIER_PAID.code}:{sheet.id}:{key.value}"[:200],
        values={
            "number": sheet.number,
            "amount": payment.net_amount,
            "withheld": payment.wht_amount,
            "currency": sheet.currency_code,
            "date": sheet.value_date,
            "reference": sheet.reference or "",
            "bills": ", ".join(x.supplier_number for x in paid),
        },
        audiences={"recipient": (sheet.supplier,)},
        about=("payables.supplier_payment", sheet.id),
    )


after_action(_tell)

module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, SUPPLIER_PAID),
        Contribution(MESSAGE_TEXTS_POINT, TEXT),
    ),
)

__all__ = ["SUPPLIER_PAID", "TEXT", "module_with_notices"]
