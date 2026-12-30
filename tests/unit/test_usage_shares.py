"""Which shares of a month's data are told at, and what is left.

New from the definitions; not run.
"""

from __future__ import annotations

from dotmac_usage_rating.month_use import MonthUse, shares


def test_shares_are_read_in_order_and_nonsense_is_left_out() -> None:
    assert shares("100, 80,80,half,0,150,") == [80, 100]
    assert shares("") == []


def test_left_is_never_below_nothing() -> None:
    assert MonthUse(used=30, held=100).left == 70
    assert MonthUse(used=130, held=100).left == 0
