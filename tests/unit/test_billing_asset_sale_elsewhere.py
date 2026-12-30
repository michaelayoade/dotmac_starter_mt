"""S9: an application without assets offers the asset line where the company
says sales are booked in another system. Written, not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_billing import asset_sales, invoice_draft
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize("elsewhere", [False, True])
def test_the_line_follows_the_company_setting(monkeypatch, elsewhere) -> None:
    monkeypatch.setattr(invoice_draft, "sells_assets", lambda: False)
    monkeypatch.setattr(
        invoice_draft,
        "sold_elsewhere",
        stand_in(invoice_draft.sold_elsewhere, lambda *a: elsewhere),
    )

    assert invoice_draft._offered_for(None, uuid4(), "asset_sale") is elsewhere
    assert invoice_draft._offered_for(None, uuid4(), "service") is True


@pytest.mark.parametrize(("assets", "books"), [(True, False), (False, True)])
def test_the_setting_counts_for_nothing_beside_assets_or_a_ledger(
    monkeypatch, assets, books
) -> None:
    monkeypatch.setattr(asset_sales, "sells_assets", lambda: assets)
    monkeypatch.setattr(asset_sales, "has_books", lambda: books)
    monkeypatch.setattr(asset_sales, "resolve", lambda *a, **k: True)

    assert asset_sales.sold_elsewhere(None, uuid4()) is False
