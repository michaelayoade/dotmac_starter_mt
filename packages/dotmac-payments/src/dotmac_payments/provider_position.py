"""What a provider says it holds, and its payouts, for whoever compares them with
the books. Reads only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.display import company_zone
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payments.given_back import given_back
from dotmac_payments.models import (
    PaymentConfirmation,
    ProviderPayout,
    ProviderPayoutLine,
)
from dotmac_payments.returns import standing_losses

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class ProviderPosition:
    #: Confirmed payments by the provider's reference.
    confirmed: dict[str, Decimal]
    #: Refunds and chargebacks done, losses of standing returns included.
    given_back: Decimal
    #: Each payout that stands: what left the provider and is still to book.
    paid_out: dict[UUID, Decimal]


@dataclass(frozen=True, slots=True)
class PayoutStanding:
    id: UUID
    recorded_at: datetime
    withdrawn_at: datetime | None
    net_amount: Decimal


def provider_currencies(db: Session, tenant_id: UUID) -> tuple[tuple[str, str], ...]:
    """Each provider and currency with a confirmed payment."""
    seen = db.execute(
        select(PaymentConfirmation.provider_type, PaymentConfirmation.currency_code)
        .where(PaymentConfirmation.tenant_id == tenant_id)
        .distinct()
    ).all()
    return tuple(sorted((str(p), str(c)) for p, c in seen))


def provider_position(
    db: Session, tenant_id: UUID, provider: str, currency: str, upto: date
) -> ProviderPosition:
    end = datetime.combine(
        upto + timedelta(days=1), time(), company_zone(db, tenant_id)
    )
    confirmed = {
        reference: Decimal(amount)
        for reference, amount in db.execute(
            select(
                PaymentConfirmation.external_reference,
                PaymentConfirmation.confirmed_amount,
            )
            .where(
                PaymentConfirmation.tenant_id == tenant_id,
                PaymentConfirmation.provider_type == provider,
                PaymentConfirmation.currency_code == currency,
                PaymentConfirmation.observed_at < end,
            )
            .order_by(PaymentConfirmation.observed_at)
        )
    }
    back = sum(
        given_back(
            db, tenant_id, provider=provider, currency=currency, before=end
        ).values(),
        _ZERO,
    ) + standing_losses(db, tenant_id, provider=provider, currency=currency, before=end)
    payouts = {
        x.id: x
        for x in db.scalars(
            select(ProviderPayout).where(
                ProviderPayout.tenant_id == tenant_id,
                ProviderPayout.provider_type == provider,
                ProviderPayout.currency_code == currency,
                ProviderPayout.withdrawn_at.is_(None),
                ProviderPayout.paid_on <= upto,
            )
        )
    }
    gross: dict[UUID, Decimal] = {}
    for payout_id, amount in db.execute(
        select(ProviderPayoutLine.payout_id, ProviderPayoutLine.gross_amount).where(
            ProviderPayoutLine.tenant_id == tenant_id,
            ProviderPayoutLine.payout_id.in_(payouts),
        )
    ):
        gross[payout_id] = gross.get(payout_id, _ZERO) + Decimal(amount)
    return ProviderPosition(
        confirmed,
        back,
        {
            one.id: gross.get(one.id, _ZERO)
            - Decimal(one.taken_off)
            + Decimal(one.brought_back)
            for one in payouts.values()
        },
    )


def payout_standings(db: Session, tenant_id: UUID) -> tuple[PayoutStanding, ...]:
    """Every payout recorded, taken back or not."""
    return tuple(
        PayoutStanding(x.id, x.recorded_at, x.withdrawn_at, Decimal(x.net_amount))
        for x in db.scalars(
            select(ProviderPayout).where(ProviderPayout.tenant_id == tenant_id)
        )
    )


__all__ = [
    "PayoutStanding",
    "ProviderPosition",
    "payout_standings",
    "provider_currencies",
    "provider_position",
]
