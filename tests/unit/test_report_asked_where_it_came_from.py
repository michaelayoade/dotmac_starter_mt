"""A report about a reference never asked keeps its connection (D-658)."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from dotmac_payments import reports


def test_a_report_carries_the_connection_it_came_from() -> None:
    connection = uuid4()
    said = reports.ProviderSaid(
        "k",
        "unknown_reference",
        "PAYSTACK",
        "r",
        Decimal(1),
        "NGN",
        connection_id=connection,
    )
    assert said.connection_id == connection
