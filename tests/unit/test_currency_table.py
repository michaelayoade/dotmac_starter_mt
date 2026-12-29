"""The kernel's currency list is ISO 4217: the number of decimals an amount has."""

from __future__ import annotations

import pytest
from dotmac_kernel import money
from dotmac_kernel.money import currency, registered_currency


@pytest.mark.parametrize(
    ("code", "decimals"),
    [
        ("NGN", 2),
        ("USD", 2),
        ("EUR", 2),
        ("GBP", 2),
        ("JPY", 0),
        ("XOF", 0),
        ("KWD", 3),
        ("TND", 3),
        ("CLF", 4),
        ("ZWG", 2),
    ],
)
def test_decimals_are_the_official_ones(code: str, decimals: int) -> None:
    found = registered_currency(code.lower())
    assert found is not None and found.minor_units == decimals
    assert currency(code).minor_units == decimals


@pytest.mark.parametrize("code", ["XAU", "XXX", "XTS", "ABC", "Naira", ""])
def test_what_has_no_decimals_is_not_listed(code: str) -> None:
    assert registered_currency(code) is None


def test_the_list_is_whole_and_fixed() -> None:
    assert len(money._REGISTRY) == 165
    assert not hasattr(money, "register_currency")
