"""One company currency: the company's settings say it and the books follow.

Not run: testing is off."""

import pytest
from dotmac_accounting.contracts import PostingConfigRefused
from dotmac_accounting.posting_settings import one_currency
from dotmac_kernel.display import COMPANY_CURRENCY


def test_either_may_say_it() -> None:
    assert one_currency("", "ngn") == "NGN"
    assert one_currency("USD", "") == "USD"
    assert one_currency("", "") == ""


def test_two_different_ones_are_refused() -> None:
    with pytest.raises(PostingConfigRefused, match="functional_currency_differs"):
        one_currency("NGN", "USD")


def test_only_a_listed_currency_is_saved() -> None:
    assert COMPANY_CURRENCY.default == ""
    assert COMPANY_CURRENCY.validator is not None
    with pytest.raises(ValueError, match="not a listed currency"):
        COMPANY_CURRENCY.validator("ZZZ")
