"""The tables a comparison of a provider's money reads here: names only, for a
money check of another module to say what it reads."""

from __future__ import annotations

from dotmac_payments.models import (
    PaymentCashOutcome,
    PaymentConfirmation,
    ProviderPayout,
    ProviderPayoutLine,
    ProviderReport,
    ProviderReportAnswer,
    ProviderReturn,
)

PROVIDER_MONEY_TABLES_OF_PAYMENTS = tuple(
    model.__table__.fullname
    for model in (
        PaymentCashOutcome,
        PaymentConfirmation,
        ProviderPayout,
        ProviderPayoutLine,
        ProviderReturn,
        ProviderReportAnswer,
        ProviderReport,
    )
)

#: What a check of the payouts' bookings reads here.
PAYOUT_TABLES = (ProviderPayout.__table__.fullname,)
