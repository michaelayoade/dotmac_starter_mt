"""The payments of a payout as a person writes them. Not run: testing is off."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_payments.desk import payout_lines


def test_one_payment_on_each_line() -> None:
    found = payout_lines("REF-1 10,000.00\n\n REF-2 500 \n", 2)
    assert [(line.external_reference, line.gross) for line in found] == [
        ("REF-1", Decimal("10000.00")),
        ("REF-2", Decimal("500")),
    ]


@pytest.mark.parametrize(
    "said",
    [
        "",
        "REF-1",
        "REF-1 abc",
        "REF-1 -5",
        "A B 5",
        "REF-1 0",
        "REF-1 1.000,00",  # would be read as one
        "REF-1 10.005",  # more decimals than two
        "REF-1 5\nREF-1 5",
    ],
)
def test_anything_else_is_refused(said) -> None:
    with pytest.raises(ActionRefused):
        payout_lines(said, 2)
