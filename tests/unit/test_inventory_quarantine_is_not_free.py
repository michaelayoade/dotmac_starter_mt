"""What lies in quarantine is not sent out as free. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory.posting import _held_back


def test_only_what_nobody_holds_in_a_quarantined_lot_is_taken_off() -> None:
    item, store, bad, good = (SimpleNamespace(id=uuid4()) for _ in range(4))
    held = SimpleNamespace(quantity_on_hand=Decimal(5), quantity_reserved=Decimal(2))
    rows = SimpleNamespace(
        lots={
            (item.id, "A"): SimpleNamespace(id=bad.id, status="quarantined"),
            (item.id, "B"): SimpleNamespace(id=good.id, status="available"),
        },
        lot_balances={(bad.id, store.id): held, (good.id, store.id): held},
    )
    assert _held_back(rows, item, store) == 3  # type: ignore[arg-type]
