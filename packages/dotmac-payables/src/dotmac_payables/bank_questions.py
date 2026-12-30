"""The questions of a payment where banking needs a person's word: by hand or in
a bank file, from which bank account, and whether the money left it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.suggestions import Suggestion, suggested

from dotmac_payables.with_bank import bank, bank_runs

#: Banking's claim kind of a supplier payment, and of money paid ahead.
PAYMENT_PAID = "payables.supplier_payment"
ADVANCE_PAID = "payables.supplier_advance"
REFUND_RECEIVED = "payables.supplier_refund"
#: The two ways of `SupplierPaymentSheet.paid_by`.
HAND, BY_BANK = "hand", "bank"


def _sheet_accounts(ctx: Any, record_id: UUID) -> list[Suggestion]:
    from dotmac_payables.records import SupplierPaymentSheet

    row = ctx.db.get(SupplierPaymentSheet, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return list(bank().accounts_to_choose(ctx.db, ctx.tenant_id, row.paid_from_account))


def _sheet_ways(ctx: Any, record_id: UUID) -> list[Suggestion]:
    if not bank_runs():
        return []  # every payment is made by hand
    return [Suggestion(HAND, "By hand"), Suggestion(BY_BANK, "In a bank file")]


def said_how(values: Mapping[str, Any] | None) -> str:
    """By hand or by bank, held from approval on. Asked where there is a choice."""
    if not bank_runs():
        return HAND
    said = str((values or {}).get("how_paid") or "")
    if said not in (HAND, BY_BANK):
        raise BadRequestError("Say how it is paid: by hand or in a bank file.")
    return said


def _advance_accounts(ctx: Any, record_id: UUID) -> list[Suggestion]:
    from dotmac_payables.records import SupplierAdvance

    row = ctx.db.get(SupplierAdvance, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return list(bank().accounts_to_choose(ctx.db, ctx.tenant_id, row.paid_from_account))


def _sheet_left(ctx: Any, record_id: UUID) -> list[Suggestion]:
    from dotmac_payables.records import SupplierPaymentSheet

    row = ctx.db.get(SupplierPaymentSheet, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not row.payment:
        return []
    return list(
        bank().left_choices(ctx.db, ctx.tenant_id, PAYMENT_PAID, UUID(row.payment))
    )


def _advance_left(ctx: Any, record_id: UUID) -> list[Suggestion]:
    return list(bank().left_choices(ctx.db, ctx.tenant_id, ADVANCE_PAID, record_id))


def _refund_left(ctx: Any, record_id: UUID) -> list[Suggestion]:
    return list(
        bank().left_choices(
            ctx.db, ctx.tenant_id, REFUND_RECEIVED, record_id, coming_in=True
        )
    )


def _refund_arrives(ctx: Any, record_id: UUID) -> list[Suggestion]:
    """For a refund of an advance with tax kept back: what the bank shows."""
    from dotmac_payables.records import SupplierAdvance, SupplierRefund
    from dotmac_payables.refunds import tax_share

    refund = ctx.db.get(SupplierRefund, record_id)
    if refund is None or refund.tenant_id != ctx.tenant_id or not refund.advance:
        return []
    advance = ctx.db.get(SupplierAdvance, refund.advance)
    if advance is None or not (share := tax_share(advance, refund.refunded)):
        return []
    return [
        Suggestion(
            "yes",
            f"{refund.refunded - share} {refund.currency_code} reached the bank; "
            f"{share} was kept back as tax",
        )
    ]


_WHICH = "Bank account (only where several share the ledger account)"
_LEFT = "Did the money leave the bank?"

SHEET_HOW = {"how_paid": suggested("How it is paid", of=_sheet_ways)}
SHEET_WHICH = {"bank_account": suggested(_WHICH, of=_sheet_accounts)}
ADVANCE_WHICH = {"bank_account": suggested(_WHICH, of=_advance_accounts)}
REFUND_ARRIVES = {
    "reaches_bank": suggested(
        "What reached the bank (advance with tax kept back)", of=_refund_arrives
    )
}
REFUND_LEFT = {
    "money_left": suggested("Did the money reach the bank?", of=_refund_left)
}
SHEET_LEFT = {"money_left": suggested(_LEFT, of=_sheet_left)}
ADVANCE_LEFT = {"money_left": suggested(_LEFT, of=_advance_left)}


def said_left(values: Mapping[str, Any] | None, asked: bool) -> bool | None:
    """``asked``: there is a note at the bank, so the answer is needed."""
    said = str((values or {}).get("money_left") or "")
    if said in ("yes", "no"):
        return said == "yes"
    if asked:
        raise BadRequestError("Say whether the money left the bank.")
    return None
