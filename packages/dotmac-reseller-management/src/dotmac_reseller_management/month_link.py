"""A reseller's month in orders and money, over their own customers only.

Read here because reseller management knows nothing of sales or billing. Only
what happened since a customer came to the reseller counts, and only while they
are theirs and theirs to see.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_billing.models import BillingAccount, BillingDocument, ConfirmedSettlement
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import currency
from dotmac_sales.models import SalesOrder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_reseller_management import definitions
from dotmac_reseller_management.models import ResellerCustomerAccountBinding

_BOUND = ResellerCustomerAccountBinding


def _theirs(statement: Any, tenant_id: UUID, accounts: Any, customer: Any, at: Any):
    """Joined to the binding in force, from the day it was made."""
    return statement.join(
        _BOUND,
        (_BOUND.tenant_id == tenant_id)
        & (_BOUND.customer_id == customer)
        & (_BOUND.account_id.in_(accounts))
        & (_BOUND.customer_id.in_(accounts))
        & (_BOUND.ended_at.is_(None))
        & (at >= _BOUND.bound_at),
    )


def _money(db: Session, statement: Any) -> str:
    """Each currency by itself, never added together."""
    return (
        ", ".join(
            f"{total:,.{currency(code).minor_units}f} {code}"
            for code, total in db.execute(statement)
        )
        or "0"
    )


def figures(
    db: Session,
    tenant_id: UUID,
    accounts: Any,
    periods: Sequence[tuple[str, datetime, datetime | None]],
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for said, start, end in periods:

        def within(at: Any, start: datetime = start, end: datetime | None = end) -> Any:
            return (at >= start) if end is None else (at >= start) & (at < end)

        orders = _theirs(
            select(func.count()).select_from(SalesOrder),
            tenant_id,
            accounts,
            SalesOrder.customer_ref,
            SalesOrder.created_at,
        ).where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.status == "confirmed",
            within(SalesOrder.created_at),
        )
        out.append((f"Orders {said}", str(db.scalar(orders))))
        for label, kind in (("Invoiced", "invoice"), ("Credited", "credit_note")):
            on_account = select(
                BillingDocument.currency, func.sum(BillingDocument.grand_total)
            ).join(
                BillingAccount,
                (BillingAccount.tenant_id == tenant_id)
                & (BillingAccount.id == BillingDocument.billing_account_id),
            )
            found = _theirs(
                on_account,
                tenant_id,
                accounts,
                BillingAccount.customer_id,
                BillingDocument.issued_at,
            ).where(
                BillingDocument.tenant_id == tenant_id,
                BillingDocument.lifecycle == "issued",
                BillingDocument.document_kind == kind,
                within(BillingDocument.issued_at),
            )
            out.append(
                (
                    f"{label} {said}",
                    _money(db, found.group_by(BillingDocument.currency)),
                )
            )
        paid = select(
            ConfirmedSettlement.currency, func.sum(ConfirmedSettlement.amount)
        ).join(
            BillingAccount,
            (BillingAccount.tenant_id == tenant_id)
            & (BillingAccount.id == ConfirmedSettlement.billing_account_id),
        )
        received = _theirs(
            paid,
            tenant_id,
            accounts,
            BillingAccount.customer_id,
            ConfirmedSettlement.occurred_at,
        ).where(
            ConfirmedSettlement.tenant_id == tenant_id,
            within(ConfirmedSettlement.occurred_at),
        )
        out.append(
            (
                f"Payments received {said}",
                _money(db, received.group_by(ConfirmedSettlement.currency)),
            )
        )
    return out


if figures not in definitions.MONTH_FIGURES:
    definitions.MONTH_FIGURES.append(figures)

module = ModuleManifest(
    code="reseller_month",
    version="0.1.0",
    joins=("reseller_management", "sales", "billing"),
    effects=("none",),
)

__all__ = ["figures", "module"]
