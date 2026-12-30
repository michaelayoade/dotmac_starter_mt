"""The ledger accounts payables books on by name (``accounting.held_accounts``)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_payables.models import (
    CreditNote,
    CreditNoteLine,
    PaymentObligation,
    SupplierInvoice,
    SupplierInvoiceLine,
    SupplierPayment,
    TaxDeferralPolicy,
)
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierPaymentSheet,
    SupplierTerms,
)
from dotmac_payables.withholding import ACCOUNT

#: Not yet booked: what they name is still to be used.
_BILL = ("draft", "waiting")
_SHEET = ("draft", "approved")
_INVOICE = ("DRAFT", "SUBMITTED")


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """Suppliers' usual accounts, everything not yet booked, what is booked and
    still to be paid, taken off or paid back, the deferral policies and the
    withholding setting. Settled ones are history."""
    out: dict[str, tuple[str, bool]] = {}

    def hold(account: object, who: str, running: bool) -> None:
        ref = str(account or "").strip().lower()
        if ref and (running or ref not in out):
            out[ref] = (who, running)

    def every(who: str, statement: Any) -> None:
        for row in db.execute(statement):
            for account in row:
                hold(account, who, True)

    for terms in db.scalars(
        select(SupplierTerms).where(SupplierTerms.tenant_id == tenant_id)
    ):
        for account in (
            terms.expense_account,
            terms.liability_account,
            terms.tax_account,
        ):
            hold(account, "a supplier's usual accounts", True)

    # drafts, as the forms keep them
    every(
        "a supplier bill not yet booked",
        select(SupplierBill.liability_account).where(
            SupplierBill.tenant_id == tenant_id, SupplierBill.status.in_(_BILL)
        ),
    )
    every(
        "a supplier bill not yet booked",
        select(SupplierBillLine.expense_account, SupplierBillLine.tax_account)
        .join(
            SupplierBill,
            (SupplierBill.tenant_id == SupplierBillLine.tenant_id)
            & (SupplierBill.id == SupplierBillLine.bill),
        )
        .where(SupplierBill.tenant_id == tenant_id, SupplierBill.status.in_(_BILL)),
    )
    every(
        "a supplier credit not yet booked",
        select(SupplierCredit.liability_account).where(
            SupplierCredit.tenant_id == tenant_id, SupplierCredit.status == "draft"
        ),
    )
    every(
        "a supplier credit not yet booked",
        select(SupplierCreditLine.expense_account, SupplierCreditLine.tax_account)
        .join(
            SupplierCredit,
            (SupplierCredit.tenant_id == SupplierCreditLine.tenant_id)
            & (SupplierCredit.id == SupplierCreditLine.credit),
        )
        .where(SupplierCredit.tenant_id == tenant_id, SupplierCredit.status == "draft"),
    )
    every(
        "a payment sheet not yet paid",
        select(SupplierPaymentSheet.paid_from_account).where(
            SupplierPaymentSheet.tenant_id == tenant_id,
            SupplierPaymentSheet.status.in_(_SHEET),
        ),
    )
    for paid_from, advance in db.execute(
        select(
            SupplierAdvance.paid_from_account, SupplierAdvance.advance_account
        ).where(
            SupplierAdvance.tenant_id == tenant_id,
            or_(
                SupplierAdvance.status == "draft",
                (SupplierAdvance.status == "paid")
                & (
                    SupplierAdvance.paid
                    > func.coalesce(SupplierAdvance.used, 0)
                    + func.coalesce(SupplierAdvance.refunded, 0)
                ),
            ),
        )
    ):
        hold(paid_from, "a supplier advance not yet used", True)
        hold(advance, "a supplier advance not yet used", True)

    # booked, or on their way
    every(
        "a supplier invoice still to be paid",
        select(SupplierInvoice.liability_account_ref).where(
            SupplierInvoice.tenant_id == tenant_id,
            or_(
                SupplierInvoice.status.in_(_INVOICE),
                SupplierInvoice.id.in_(
                    select(PaymentObligation.invoice_id).where(
                        PaymentObligation.tenant_id == tenant_id,
                        PaymentObligation.status != "SETTLED",
                    )
                ),
            ),
        ),
    )
    every(
        "a supplier invoice not yet approved",
        select(
            SupplierInvoiceLine.posting_account_ref,
            SupplierInvoiceLine.tax_account_ref,
        )
        .join(
            SupplierInvoice,
            (SupplierInvoice.tenant_id == SupplierInvoiceLine.tenant_id)
            & (SupplierInvoice.id == SupplierInvoiceLine.invoice_id),
        )
        .where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.status.in_(_INVOICE),
        ),
    )
    every(
        "a supplier credit note not yet used",
        select(CreditNote.liability_account_ref).where(
            CreditNote.tenant_id == tenant_id,
            or_(
                CreditNote.status.in_(_INVOICE),
                (CreditNote.status == "APPROVED") & (CreditNote.available_amount > 0),
            ),
        ),
    )
    every(
        "a supplier credit note not yet approved",
        select(CreditNoteLine.posting_account_ref, CreditNoteLine.tax_account_ref)
        .join(
            CreditNote,
            (CreditNote.tenant_id == CreditNoteLine.tenant_id)
            & (CreditNote.id == CreditNoteLine.credit_note_id),
        )
        .where(CreditNote.tenant_id == tenant_id, CreditNote.status.in_(_INVOICE)),
    )
    every(
        "a supplier payment not yet recorded",
        select(SupplierPayment.cash_account_ref).where(
            SupplierPayment.tenant_id == tenant_id,
            SupplierPayment.status.in_(("DRAFT", "APPROVED")),
        ),
    )
    every(
        "a tax deferral policy",
        select(
            TaxDeferralPolicy.deferral_account_ref,
            TaxDeferralPolicy.release_account_ref,
        ).where(TaxDeferralPolicy.tenant_id == tenant_id),
    )
    hold(
        resolve(db, ACCOUNT, tenant_id=tenant_id),
        f"the payables setting '{ACCOUNT.label}'",
        True,
    )
    return out
