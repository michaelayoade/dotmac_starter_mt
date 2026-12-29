"""The ledger accounts expenses book on by name (``accounting.held_accounts``)."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses.models import (
    CashAdvance,
    ClaimLiability,
    ClaimLiabilityLine,
    ExpenseCategory,
)
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT, OWED_ACCOUNT, VAT_ACCOUNT

#: Still to be settled: the settlement books on the accounts frozen on it.
_OPEN_LIABILITIES = ("open", "partially_settled")


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """Categories, the three settings, claims still to be paid and advances paid
    out and not yet accounted for. Settled ones are history."""
    out: dict[str, tuple[str, bool]] = {}

    def hold(account: object, who: str, running: bool) -> None:
        ref = str(account or "").strip().lower()
        if ref and (running or ref not in out):
            out[ref] = (who, running)

    categories = db.execute(
        select(
            ExpenseCategory.expense_account_id,
            ExpenseCategory.name,
            ExpenseCategory.is_active,
        ).where(ExpenseCategory.tenant_id == tenant_id)
    )
    for account, name, active in categories:
        hold(account, f"the expense category {name}", active)
    for spec in (OWED_ACCOUNT, ADVANCE_ACCOUNT, VAT_ACCOUNT):
        hold(
            resolve(db, spec, tenant_id=tenant_id),
            f"the expense setting '{spec.label}'",
            True,
        )
    open_ones = (
        ClaimLiability.tenant_id == tenant_id,
        ClaimLiability.status.in_(_OPEN_LIABILITIES),
    )
    for account in db.scalars(
        select(ClaimLiability.liability_account_ref).where(*open_ones)
    ):
        hold(account, "an expense claim still to be paid", True)
    lines = db.execute(
        select(
            ClaimLiabilityLine.expense_account_ref,
            ClaimLiabilityLine.tax_account_ref,
        )
        .join(
            ClaimLiability,
            (ClaimLiability.tenant_id == ClaimLiabilityLine.tenant_id)
            & (ClaimLiability.id == ClaimLiabilityLine.liability_id),
        )
        .where(*open_ones)
    )
    for expense, tax in lines:
        hold(expense, "an expense claim still to be paid", True)
        hold(tax, "an expense claim still to be paid", True)
    for account in db.scalars(
        select(CashAdvance.paid_from_account_id).where(
            CashAdvance.tenant_id == tenant_id,
            CashAdvance.status == "paid_out",
            CashAdvance.paid_from_account_id.is_not(None),
        )
    ):
        hold(account, "a cash advance not yet accounted for", True)
    return out
