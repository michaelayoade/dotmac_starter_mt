"""What other modules may ask of payments: named columns, never a table."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_payments.models import PaymentConfirmation, PaymentIntent, ProviderReport

#: What `confirmations_seen` reads, for a money check that names its tables.
CONFIRMATION_TABLES = tuple(
    model.__table__.fullname
    for model in (PaymentConfirmation, PaymentIntent, ProviderReport)
)


def confirmations_seen(tenant_id: UUID) -> sa.Select[Any]:
    """Every payment confirmation of one company: ``tenant_id, id, observed_at,
    recorded_at, amount, provider_type, external_reference, set_aside``.
    ``set_aside``: a person named the provider's report of its intent as money
    already in, or as sent back.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    c, i, r = PaymentConfirmation, PaymentIntent, ProviderReport
    named = (
        sa.select(i.id)
        .join(
            r,
            (r.tenant_id == i.tenant_id) & (r.external_reference == i.reference),
        )
        .where(
            i.tenant_id == c.tenant_id,
            i.id == c.intent_id,
            r.outcome.in_(("same_payment", "sent_back")),
            # money of another account sets no payment of ours aside
            r.kind != "another_account",
        )
        .correlate(c)
    )
    return sa.select(
        c.tenant_id,
        c.id,
        c.observed_at,
        c.created_at.label("recorded_at"),
        c.confirmed_amount.label("amount"),
        c.provider_type,
        c.external_reference,
        named.exists().label("set_aside"),
    ).where(c.tenant_id == tenant_id)


__all__ = ["CONFIRMATION_TABLES", "confirmations_seen"]
