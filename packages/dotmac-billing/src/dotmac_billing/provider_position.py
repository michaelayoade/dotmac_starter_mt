"""What Billing holds of the providers' money, for whoever compares a provider's
own figures with the books. Reads only."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.booking import ledger_account_for
from dotmac_posting_contracts import BILLING_OWNER, CASH, SOURCE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing.models import (
    ConfirmedSettlement,
    PayoutBooking,
    SettlementCashDestination,
)


def cash_account_of(db: Session, tenant_id: UUID, source: str) -> str | None:
    """The ledger account money of this source is booked to."""
    return ledger_account_for(db, tenant_id, BILLING_OWNER, CASH, ((SOURCE, source),))


#: PostgreSQL's driver takes at most 65,535 values in one question (D-1189).
_PIECE = 5000


def _pieces(keys: Collection[str]) -> Iterator[list[str]]:
    every = list(keys)
    for at in range(0, len(every), _PIECE):
        yield every[at : at + _PIECE]


def settlements_in_a_bank(
    db: Session, tenant_id: UUID, source_system: str, keys: Collection[str]
) -> frozenset[str]:
    """Those of ``keys`` whose money came into a bank account."""
    paid, banked = ConfirmedSettlement, SettlementCashDestination
    found: set[str] = set()
    for piece in _pieces(keys):
        found.update(
            db.scalars(
                select(paid.source_settlement_key)
                .join(
                    banked,
                    (banked.tenant_id == paid.tenant_id)
                    & (banked.settlement_id == paid.id),
                )
                .where(
                    paid.tenant_id == tenant_id,
                    paid.source_system == source_system,
                    paid.source_settlement_key.in_(piece),
                )
            )
        )
    return frozenset(found)


def settlements_recorded(
    db: Session, tenant_id: UUID, source_system: str, keys: Collection[str]
) -> frozenset[str]:
    """Those of ``keys`` that are a settlement here."""
    found: set[str] = set()
    for piece in _pieces(keys):
        found.update(
            db.scalars(
                select(ConfirmedSettlement.source_settlement_key).where(
                    ConfirmedSettlement.tenant_id == tenant_id,
                    ConfirmedSettlement.source_system == source_system,
                    ConfirmedSettlement.source_settlement_key.in_(piece),
                )
            )
        )
    return frozenset(found)


def booked_payouts(db: Session, tenant_id: UUID) -> dict[UUID, tuple[UUID, Decimal]]:
    """Each payout whose booking stands: the booking and its gross amount."""
    return {
        row.payout_id: (row.id, Decimal(row.gross))
        for row in db.execute(
            select(
                PayoutBooking.id, PayoutBooking.payout_id, PayoutBooking.gross
            ).where(
                PayoutBooking.tenant_id == tenant_id,
                PayoutBooking.status == "booked",
            )
        )
    }


__all__ = [
    "booked_payouts",
    "cash_account_of",
    "settlements_in_a_bank",
    "settlements_recorded",
]
