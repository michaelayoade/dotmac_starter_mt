"""Goods sent back and prices undone. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_payables.capitalise import _pieces, check_way
from dotmac_payables.contracts import InvalidTransition
from dotmac_procurement import capitalise, returns


def test_the_way_a_price_went_is_kept_with_the_piece() -> None:
    assert [way for _, _, way in _pieces("1,2:5.00,3:20.00:e")] == ["", "", "e"]


def test_a_price_is_not_undone_the_other_way() -> None:
    check_way("e", "expense")
    check_way("", "cost")
    with pytest.raises(InvalidTransition, match="went to expense"):
        check_way("e", "cost")
    with pytest.raises(InvalidTransition, match="asset's cost"):
        check_way("", "expense")


def test_a_return_undone_brings_the_asset_back_in_company_money(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cost kept on the return line is company money (D-1336): an order in
    another currency must not lend it its name."""
    order = SimpleNamespace(currency_code="USD", supplier_ref="supplier")
    ordered = SimpleNamespace(
        id=uuid4(), description="Laptop", asset_category_id=uuid4()
    )
    line = SimpleNamespace(asset_pieces='[[1, "1500000.00", "SN-1"]]')
    receipt = SimpleNamespace(received_on=None)
    made: list[dict[str, object]] = []
    maker = SimpleNamespace(make=lambda ctx, **given: made.append(given))
    monkeypatch.setattr(returns, "_document", lambda *a: (None, receipt, order))
    monkeypatch.setattr(returns, "_quantities", lambda *a: [(line, None, ordered)])
    monkeypatch.setattr(capitalise, "maker", lambda: maker)
    monkeypatch.setattr(returns, "company_currency", lambda *a: "NGN")

    returns._remake_assets(SimpleNamespace(db=None, tenant_id=uuid4()), uuid4())

    [given] = made
    assert (given["cost"], given["currency"]) == (Decimal("1500000.00"), "NGN")
