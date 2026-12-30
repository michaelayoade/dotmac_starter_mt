"""Goods received in another currency. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from dotmac_procurement import capitalise
from dotmac_procurement.receiving import rate_of


def test_a_receipt_without_a_rate_is_in_company_money() -> None:
    assert rate_of(SimpleNamespace(rate=None)) == Decimal(1)


def test_assets_take_the_receipts_rate_and_the_pieces_add_up(monkeypatch) -> None:
    monkeypatch.setattr(capitalise.ports, "billed_piece", lambda *a: None)
    ordered = SimpleNamespace(
        id=uuid.uuid4(), unit_price=Decimal("3.33"), quantity_ordered=Decimal(3)
    )
    monkeypatch.setattr(capitalise, "line_value", lambda line, q: Decimal("9.99"))

    costs = capitalise.piece_costs(
        None, None, ordered, [1, 2, 3], Decimal(3), Decimal("1500.5")
    )

    assert sum(costs) == Decimal("14990.00")
