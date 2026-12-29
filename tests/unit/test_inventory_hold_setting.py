"""A hold lapses only when somebody says after how many days. Not run."""

from __future__ import annotations

from dotmac_inventory.settings import SALE_HOLD_DAYS


def test_a_hold_never_lapses_until_set() -> None:
    assert SALE_HOLD_DAYS.default == 0
