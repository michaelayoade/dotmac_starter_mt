"""A further book opened on an asset in use: a draft says what it stands at."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import books


@pytest.mark.parametrize("cost,written", [("100", "101"), ("100", "-1")])
def test_written_off_stays_within_the_cost(
    monkeypatch: pytest.MonkeyPatch, cost: str, written: str
) -> None:
    monkeypatch.setattr(books, "ledger_book_of", lambda *a: SimpleNamespace())
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))
    values = {
        "asset_id": uuid4(),
        "cost": Decimal(cost),
        "written_off": Decimal(written),
    }

    with pytest.raises(ValueError):
        books.create_opening(ctx, uuid4(), values)  # type: ignore[arg-type]
