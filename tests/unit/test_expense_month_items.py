"""What expenses contributes to the month's open items."""

from __future__ import annotations

from dotmac_expenses.month import MONTH_CLAIMS, MONTH_ITEMS


def test_it_warns_unless_said_otherwise() -> None:
    assert MONTH_CLAIMS.default == "warn"
    assert MONTH_CLAIMS.allowed == {"nothing", "warn", "block"}


def test_it_keeps_the_contract() -> None:
    target = MONTH_ITEMS.target
    assert target.level is MONTH_CLAIMS
    assert target.label and target.right and target.code == MONTH_ITEMS.code
