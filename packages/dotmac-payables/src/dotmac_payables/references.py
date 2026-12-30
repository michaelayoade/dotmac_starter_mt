"""A bank's reference names one movement of money, so it is used once: once for
each bank account, and once in the whole company where nobody knows which account
the money left (a typed "Paid from": a till, or a company without Banking).
Capitals and spaces don't count. A payment taken back keeps its reference."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy import ColumnElement, SQLColumnExpression, func, or_, select, text
from sqlalchemy.orm import Session

from dotmac_payables.contracts import RefusedConflict
from dotmac_payables.models import SupplierPayment
from dotmac_payables.records import SupplierAdvance

_UNKNOWN: Final = "typed"


def _key(reference: str, bank_account: UUID | None) -> str:
    return f"{''.join(reference.split()).lower()}|{bank_account or _UNKNOWN}"


def take(
    db: Session,
    tenant_id: UUID,
    reference: str,
    bank_account: UUID | None,
    *,
    instrument: str = "",
) -> str:
    """What is kept on the payment or advance; refused where the reference was
    used. ``instrument``: "Paid from" of a payment, by which payments made
    before references were kept this way are compared."""
    key = _key(reference, bank_account)
    said = key.rpartition("|")[0]
    if db.get_bind().dialect.name == "postgresql":
        # a payment and an advance stand in two tables: one at a time
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"payables.reference:{tenant_id}:{said}"},
        )

    def used(column: SQLColumnExpression[str | None]) -> ColumnElement[bool]:
        if bank_account is None:
            # the account is not part of what was said, so of any account
            return func.substr(column, 1, len(said) + 1) == f"{said}|"
        return column.in_([key, _key(reference, None)])

    before = SupplierPayment.bank_reference == reference.strip()
    if bank_account is not None:
        before &= SupplierPayment.payer_instrument_ref == instrument
    found = [
        *db.execute(
            select(SupplierPayment.number, SupplierPayment.reference_key).where(
                SupplierPayment.tenant_id == tenant_id,
                or_(
                    used(SupplierPayment.reference_key),
                    SupplierPayment.reference_key.is_(None) & before,
                ),
            )
        ),
        *db.execute(
            select(SupplierAdvance.number, SupplierAdvance.reference_key).where(
                SupplierAdvance.tenant_id == tenant_id,
                used(SupplierAdvance.reference_key),
            )
        ),
    ]
    for number, held in found:
        # a reference may hold the sign that parts it from the account
        if held is None or held.rpartition("|")[0] == said:
            raise RefusedConflict(
                f'The bank reference "{reference.strip()}" was already used for '
                f"{number}: say the reference of this payment."
            )
    return key


__all__ = ["take"]
