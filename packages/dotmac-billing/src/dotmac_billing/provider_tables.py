"""The tables a comparison of a provider's money reads here: names only, for a
money check of another module to say what it reads."""

from __future__ import annotations

from dotmac_billing.models import (
    ConfirmedSettlement,
    PayoutBooking,
    SettlementCashDestination,
)

PROVIDER_MONEY_TABLES_OF_BILLING = tuple(
    model.__table__.fullname
    for model in (
        ConfirmedSettlement,
        PayoutBooking,
        SettlementCashDestination,
    )
)

#: What a check of the payouts' bookings reads here.
PAYOUT_BOOKING_TABLES = (PayoutBooking.__table__.fullname,)
