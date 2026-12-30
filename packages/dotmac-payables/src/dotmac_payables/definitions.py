"""The booked forms of a bill, a payment and a credit, said as definitions.

The bill, payment run and credit a person types are records of their own
(`records`). Booking one writes these, and so does taking in history. Nobody
makes or changes them by a form; who may read the source may read them.
"""

from __future__ import annotations

from typing import Any

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    day,
    existing,
    kept,
    kind,
    none,
    quantity,
    text,
)

from dotmac_payables.contracts import (
    CreditNoteStatus,
    InvoiceStatus,
    SupplierPaymentStatus,
)
from dotmac_payables.models import CreditNote, SupplierInvoice, SupplierPayment

_SHOWN = Use.LIST | Use.PAGE


def _booked(code: str, label: str, source: str, made_by: tuple[str, ...]) -> Any:
    return kind(
        code,
        label,
        read=f"payables.{source}.read",
        change=f"payables.{source}.change",
        lifecycle=none("moved only by the actions of what was typed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("booked money is reversed or voided, never deleted"),
        made_by=made_by,
    )


def _common() -> dict[str, Any]:
    return {
        "number": text("Number", 50, uses=_SHOWN | Use.SEARCH),
        "supplier_name_snapshot": text("Supplier", 255, uses=_SHOWN),
        "currency_code": text("Currency", 3, uses=_SHOWN),
    }


existing(
    SupplierInvoice,
    _booked(
        "booked_bill",
        "Booked supplier bill",
        "supplier_bill",
        ("payables.supplier_bill.book", "payables.supplier_bill.approve"),
    ),
    **_common(),
    supplier_document_number=text("Their number", 120, uses=_SHOWN),
    invoice_date=day("Billed on", uses=_SHOWN),
    total_amount=quantity("Total", uses=_SHOWN),
    status=choice("Status", InvoiceStatus, uses=_SHOWN),
)

existing(
    SupplierPayment,
    _booked(
        "booked_payment",
        "Booked supplier payment",
        "supplier_payment",
        ("payables.supplier_payment.approve",),
    ),
    **_common(),
    value_date=day("Paid on", uses=_SHOWN),
    gross_amount=quantity("Gross", uses=_SHOWN),
    net_amount=quantity("Paid", uses=_SHOWN),
    status=choice("Status", SupplierPaymentStatus, uses=_SHOWN),
)

existing(
    CreditNote,
    _booked(
        "booked_supplier_credit",
        "Booked supplier credit",
        "supplier_credit",
        ("payables.supplier_credit.book", "payables.supplier_bill.reverse"),
    ),
    **_common(),
    supplier_document_number=text("Their number", 120, uses=_SHOWN),
    credit_date=day("Credited on", uses=_SHOWN),
    total_amount=quantity("Total", uses=_SHOWN),
    status=choice("Status", CreditNoteStatus, uses=_SHOWN),
)

__all__: list[str] = []
