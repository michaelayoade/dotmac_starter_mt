"""Payroll's money check: each standing payment has its entry, and what left the
bank is what it settled and what is still unused."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from dotmac_kernel.booking import bound_ledger, has_books
from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    NotHere,
    register_money_checks,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import books
from dotmac_payroll.models import (
    SCHEMA,
    PayrollLiabilitySettlement,
    PayrollPayment,
    PayrollSettlementReversal,
)


def _wrong(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    if not has_books():
        raise NotHere  # no accounting: there are no entries to look for
    ledger = bound_ledger()
    reversed_ids = select(PayrollSettlementReversal.settlement_id).where(
        PayrollSettlementReversal.tenant_id == tenant_id
    )
    rows = db.scalars(
        select(PayrollPayment).where(
            PayrollPayment.tenant_id == tenant_id,
            PayrollPayment.status == "recorded",
        )
    ).all()
    found = []
    for payment in rows:
        wanted = [
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.payment_id == payment.id,
        ]
        # a salary that came back has an entry of its own: the payment keeps
        # its amount. A freed deduction is unused on its payment.
        if payment.kind != "salaries":
            wanted.append(PayrollLiabilitySettlement.id.not_in(reversed_ids))
        settled = sum(
            db.scalars(select(PayrollLiabilitySettlement.amount).where(*wanted)),
            Decimal(0),
        )
        entry = payment.amount == 0 or ledger.booked(
            db,
            tenant_id=tenant_id,
            owner=books.OWNER,
            kind="payroll_payment",
            document_id=payment.id,
        )
        if not entry or settled + payment.unused != payment.amount:
            found.append(MoneyRow(str(payment.id), payment.recorded_at, None))
    return tuple(found)


register_money_checks(
    MoneyCheck(
        "payroll.payment_unbooked_or_unequal",
        0,
        "payroll",
        "payroll.run.pay",
        "Compare the payment with its entry and what it settled.",
        rows=_wrong,
        tables=tuple(
            f"{SCHEMA}.{name}"
            for name in (
                "payroll_payments",
                "payroll_liability_settlements",
                "payroll_settlement_reversals",
            )
        ),
    )
)
