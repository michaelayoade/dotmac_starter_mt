"""Stock answers when a customer's device is received back."""

from __future__ import annotations

from dotmac_inventory.manifest import module


def test_pon_access_is_offered_the_shelves() -> None:
    [entry] = [
        c.entry for c in module.contributions if c.point == "pon_access.device_stock"
    ]

    assert callable(entry.target.take_back)
