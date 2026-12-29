"""Chosen bills become payment drafts: one for each supplier, currency, date
and account paid from. Approving the draft stays its own step.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import Action, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_payables.models import PaymentObligation, SupplierInvoice
from dotmac_payables.records import (
    BillStatus,
    SheetStatus,
    SupplierBill,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
)

RIGHT: Final = "payables.supplier_payment.change"


def _word(name: str, text: str) -> LocalizedText:
    return LocalizedText(f"payables.{name}", text)


_LABEL: Final = _word("pay_these", "Pay these")
_NOTHING: Final = _word("pay_these_nothing", "Nothing is left to pay on this bill")
_FROM: Final = _word("pay_these_from", "Say what it is paid from, and its account")


def _left(ctx: ListContext, bill: SupplierBill) -> Decimal:
    """Owed on the bill, less what drafts and approved payments already hold."""
    owed = ctx.db.scalar(
        select(func.sum(PaymentObligation.outstanding_amount))
        .join(SupplierInvoice, SupplierInvoice.id == PaymentObligation.invoice_id)
        .where(
            PaymentObligation.tenant_id == ctx.tenant_id,
            SupplierInvoice.procurement_ref == f"supplier_bill:{bill.id}",
        )
    )
    held = ctx.db.scalar(
        select(func.sum(SupplierPaymentSheetLine.pay))
        .join(
            SupplierPaymentSheet,
            SupplierPaymentSheet.id == SupplierPaymentSheetLine.sheet,
        )
        .where(
            SupplierPaymentSheetLine.tenant_id == ctx.tenant_id,
            SupplierPaymentSheetLine.bill == bill.id,
            SupplierPaymentSheet.status.in_((SheetStatus.DRAFT, SheetStatus.APPROVED)),
        )
    )
    return Decimal(owed or 0) - Decimal(held or 0)


def _paid_from(ctx: ListContext, values: Mapping[str, Any]) -> tuple[str, str]:
    """As said, else as the last payment was made."""
    name = str(values.get("paid_from") or "").strip()
    account = str(values.get("paid_from_account") or "").strip()
    if name and account:
        return name, account
    last = ctx.db.scalars(
        select(SupplierPaymentSheet)
        .where(
            SupplierPaymentSheet.tenant_id == ctx.tenant_id,
            SupplierPaymentSheet.status != SheetStatus.CANCELLED,
        )
        .order_by(SupplierPaymentSheet.created_at.desc())
        .limit(1)
    ).first()
    if last is None:
        raise ActionRefused(_FROM)
    return name or last.paid_from, account or last.paid_from_account


def pay_these(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    bill = ctx.db.get(SupplierBill, record_id, with_for_update=True)
    if bill is None or bill.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOTHING)
    if bill.status != BillStatus.BOOKED or (left := _left(ctx, bill)) <= 0:
        raise ActionRefused(_NOTHING)
    day = values["value_date"]
    day = day if isinstance(day, date) else date.fromisoformat(str(day))
    name, account = _paid_from(ctx, values)
    sheet = ctx.db.scalars(
        select(SupplierPaymentSheet)
        .where(
            SupplierPaymentSheet.tenant_id == ctx.tenant_id,
            SupplierPaymentSheet.status == SheetStatus.DRAFT,
            SupplierPaymentSheet.supplier == bill.supplier,
            SupplierPaymentSheet.currency_code == bill.currency_code,
            SupplierPaymentSheet.value_date == day,
            SupplierPaymentSheet.paid_from == name,
            SupplierPaymentSheet.paid_from_account == account,
        )
        .order_by(SupplierPaymentSheet.created_at)
        .limit(1)
        .with_for_update()
    ).first()
    if sheet is None:
        sheet = SupplierPaymentSheet(
            tenant_id=ctx.tenant_id,
            supplier=bill.supplier,
            value_date=day,
            currency_code=bill.currency_code,
            paid_from=name,
            paid_from_account=account,
        )
        ctx.db.add(sheet)
        ctx.db.flush()
    last = ctx.db.scalar(
        select(func.max(SupplierPaymentSheetLine.line)).where(
            SupplierPaymentSheetLine.tenant_id == ctx.tenant_id,
            SupplierPaymentSheetLine.sheet == sheet.id,
        )
    )
    ctx.db.add(
        SupplierPaymentSheetLine(
            tenant_id=ctx.tenant_id,
            sheet=sheet.id,
            line=(last or 0) + 1,
            bill=bill.id,
            pay=left,
        )
    )
    ctx.db.flush()


def _booked(record: Mapping[str, Any]) -> bool:
    held = record.get("status")
    return str(getattr(held, "value", held)).lower() == BillStatus.BOOKED.value


PAY_THESE: Final[Action] = action(
    "pay_these",
    _LABEL,
    RIGHT,
    pay_these,
    ask=(
        ActionField(
            "value_date", _word("pay_these_date", "Date"), kind="date", required=True
        ),
        ActionField("paid_from", _word("pay_these_name", "Paid from (bank or till)")),
        ActionField(
            "paid_from_account",
            _word("pay_these_account", "Paid from account"),
            kind="record",
            record="account",
        ),
    ),
    applies_to=_booked,
    confirm=_word("pay_these_confirm", "Put these bills on payment drafts?"),
    unavailable=_word("pay_these_unavailable", "Only a booked bill is paid"),
    refusals=(_NOTHING, _FROM),
    bulk=True,
)

__all__ = ["PAY_THESE", "RIGHT", "pay_these"]
