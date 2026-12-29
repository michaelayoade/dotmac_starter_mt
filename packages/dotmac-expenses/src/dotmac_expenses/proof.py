"""Whether a claim line is proven, asked in one place: hand-in, acceptance into
the books and the month's list all come here."""

from __future__ import annotations

from typing import Any

from sqlalchemy import exists, or_

from dotmac_expenses.contracts import ReceiptVerificationStatus
from dotmac_expenses.models import ExpenseClaimLine, ExpenseReceipt


def is_proven(line: ExpenseClaimLine) -> bool:
    """A receipt that was not rejected, or no proof and somebody accepted why."""
    return bool(line.no_proof_reason) or any(
        receipt.verification_status != ReceiptVerificationStatus.REJECTED
        for receipt in line.receipts
    )


def proven_sql() -> Any:
    """The same, asked of the database about ``ExpenseClaimLine``."""
    return or_(
        ExpenseClaimLine.no_proof_reason.is_not(None),
        exists().where(
            ExpenseReceipt.tenant_id == ExpenseClaimLine.tenant_id,
            ExpenseReceipt.claim_line_id == ExpenseClaimLine.id,
            ExpenseReceipt.verification_status != ReceiptVerificationStatus.REJECTED,
        ),
    )


__all__ = ["is_proven", "proven_sql"]
