"""What matching a bank line asks of billing: the account, a payment already
recorded and what of it is used. Reads only; money moves by commands."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import models, service


@dataclass(frozen=True, slots=True)
class MatchingAccount:
    id: UUID
    currency: str
    minor_units: int


@dataclass(frozen=True, slots=True)
class PaymentToMatch:
    id: UUID
    billing_account_id: UUID
    source_system: str
    currency: str
    amount: Decimal
    #: Some of it went back to who paid.
    refunded: bool


def matching_account(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> MatchingAccount | None:
    account = models.BillingAccount
    found = db.scalar(
        select(account).where(
            account.tenant_id == scope.tenant_id, account.id == account_id
        )
    )
    if found is None:
        return None
    return MatchingAccount(found.id, found.currency, found.minor_units)


def payment_to_match(
    db: Session, *, scope: TenantScope, settlement_id: UUID
) -> PaymentToMatch | None:
    payment = models.ConfirmedSettlement
    found = db.scalar(
        select(payment).where(
            payment.tenant_id == scope.tenant_id, payment.id == settlement_id
        )
    )
    if found is None:
        return None
    effect = models.AllocationEffect
    refunded = db.scalar(
        select(effect.id)
        .where(
            effect.tenant_id == scope.tenant_id,
            effect.settlement_id == found.id,
            effect.effect_kind == "refund",
        )
        .limit(1)
    )
    return PaymentToMatch(
        found.id,
        found.billing_account_id,
        found.source_system,
        found.currency,
        found.amount,
        refunded is not None,
    )


def payment_used(db: Session, *, scope: TenantScope, settlement_id: UUID) -> Decimal:
    """How much of a payment has been put on something."""
    return service._settlement_used(db, scope=scope, settlement_id=settlement_id)


def accounts_paid_from(
    db: Session, *, scope: TenantScope, settlement_ids: tuple[UUID, ...]
) -> frozenset[UUID]:
    """The accounts that were given money passed on from these payments."""
    payment = models.ConfirmedSettlement
    return frozenset(
        db.scalars(
            select(payment.billing_account_id).where(
                payment.tenant_id == scope.tenant_id,
                payment.passed_from_settlement_id.in_(settlement_ids),
            )
        )
    )


def accounts_to_lock(account_ids: tuple[UUID, ...]) -> dict[type, list[UUID]]:
    """These accounts as rows a command's caller names before anything of their
    money (``Step(also=...)``)."""
    return {models.BillingAccount: sorted(set(account_ids))}
