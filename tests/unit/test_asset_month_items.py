"""What assets contributes to the month's open items."""

from __future__ import annotations

from dotmac_assets.month import MONTH_ITEMS, MONTH_WRITE_OFF


def test_it_warns_unless_said_otherwise() -> None:
    assert MONTH_WRITE_OFF.default == "warn"
    assert MONTH_WRITE_OFF.allowed == {"nothing", "warn", "block"}


def test_it_keeps_the_contract() -> None:
    target = MONTH_ITEMS.target
    assert target.level is MONTH_WRITE_OFF
    assert target.label and target.right and target.code == MONTH_ITEMS.code
