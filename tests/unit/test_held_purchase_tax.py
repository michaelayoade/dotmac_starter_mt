"""What of a bill's held tax is still held, line by line."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from dotmac_payables.held_tax import shared_out


def test_what_was_released_comes_off_the_first_lines() -> None:
    lines = [SimpleNamespace(tax_amount=Decimal(x)) for x in (30, 50)]

    assert [left for _, left in shared_out(lines, Decimal(80))] == [30, 50]
    assert [left for _, left in shared_out(lines, Decimal(60))] == [10, 50]
    assert [left for _, left in shared_out(lines, Decimal(20))] == [20]
    assert shared_out(lines, Decimal(0)) == []
