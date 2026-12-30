"""The words of a price: charged or credited now, and from the next period."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_service_changes.prices import price_words

START = datetime(2026, 12, 1, tzinfo=UTC)
END = datetime(2026, 12, 31, tzinfo=UTC)
HALF = datetime(2026, 12, 16, tzinfo=UTC)


def _said(old: str, new: str, *, at_once: bool = True, back: bool = True) -> str:
    return price_words(
        Decimal(old),
        Decimal(new),
        "NGN",
        period=(START, END),
        now=HALF,
        at_once=at_once,
        unused_comes_back=back,
    )


@pytest.mark.parametrize(
    ("said", "first"),
    [
        (_said("1000", "2000"), "Charged now: NGN 500.00."),
        (_said("2000", "1000"), "Credited to your account now: NGN 500.00."),
        (_said("2000", "1000", back=False), "Nothing now."),
        (_said("1000", "2000", at_once=False), "Nothing now."),
        (_said("1000", "1000"), "Nothing now."),
    ],
)
def test_what_is_charged_or_credited_now(said: str, first: str) -> None:
    assert said.startswith(first)


def test_the_next_period_says_both_prices() -> None:
    assert _said("1000", "2000").endswith(
        "From the next period: NGN 2,000.00 (now NGN 1,000.00)."
    )
