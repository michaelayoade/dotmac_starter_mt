"""An amount is taken as it is or refused; never rounded on the way in."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.money import Money, MoneyError, currency, exact_amount


@pytest.mark.parametrize(
    ("code", "amount"),
    [("NGN", 4), ("NGN", Decimal("4.00")), ("NGN", Decimal("4.0500")), ("JPY", 4)],
)
def test_an_amount_the_currency_can_hold_is_kept(code, amount) -> None:
    assert exact_amount(amount, currency(code)) == Decimal(amount)


@pytest.mark.parametrize(
    ("code", "amount"),
    [("NGN", Decimal("4.005")), ("JPY", Decimal("4.5")), ("NGN", Decimal("NaN"))],
)
def test_an_amount_the_currency_cannot_hold_is_refused(code, amount) -> None:
    with pytest.raises(BadRequestError, match=code):
        exact_amount(amount, currency(code))


def test_a_float_is_not_an_amount() -> None:
    with pytest.raises(BadRequestError, match="NGN"):
        exact_amount(4.0, currency("NGN"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "made",
    [
        lambda code: Money(Decimal(4), code),
        lambda code: Money.of(4, code),
        lambda code: Money.zero(code),
    ],
    ids=["Money", "of", "zero"],
)
def test_a_code_as_text_is_refused_in_words(made) -> None:
    """D-2469: a statement line and an import gave the code of their row."""
    with pytest.raises(MoneyError, match="'NGN' is no Currency"):
        made("NGN")
    assert made(currency("NGN")).currency.code == "NGN"
