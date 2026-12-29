"""A held order gives no visit, a released one does (not run)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_sales.held import line_held


@pytest.mark.parametrize(
    ("status", "held_by", "held"),
    [
        # money was taken back and the order waits again
        ("waiting_payment", 1, True),
        # paid again: released
        ("confirmed", 1, False),
        # waiting for its first payment: not paid, so no visit either
        ("waiting_payment", None, True),
        # a taking back that left enough
        ("confirmed", None, False),
    ],
)
def test_only_an_order_waiting_for_money_holds_its_lines(
    status: str, held_by: int | None, held: bool
) -> None:
    order = SimpleNamespace(status=status, held_by=held_by)
    db = SimpleNamespace(scalar=lambda *a: order)
    assert line_held(db, None, None) is held
