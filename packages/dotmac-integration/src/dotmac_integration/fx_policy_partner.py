"""The day's exchange rates from the source connected on the connections page,
given to `fx_policy` as plain values."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_integration.live import NotConnected, live_client

RATES = "fx.rates.daily.v1"


def fetch_rates(
    db: Any, tenant_id: UUID, base: str
) -> tuple[date, dict[str, Decimal]] | None:
    """``(day, {currency: units of it for one of base})``; None where no source
    is connected."""
    try:
        client = live_client(db, tenant_id, RATES).client
    except NotConnected:
        return None
    return client.rates(base)
