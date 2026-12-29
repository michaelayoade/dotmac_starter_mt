"""Terms written again a second after their start: a May charge read at exactly
the start takes the replacing terms' price (10,000), not the replaced 18,000.

Not run: testing is off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges

START = datetime(2026, 5, 1, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def _terms(price: int, starts: datetime, ends: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(price=price, starts_at=starts, ends_at=ends)


@pytest.mark.parametrize(
    ("moment", "price"),
    [(START - SECOND, 16000), (START, 10000), (START + SECOND, 10000)],
    ids=["a second before", "at the start", "a second after"],
)
def test_the_price_at_the_start_of_terms_written_again(moment, price) -> None:
    versions = [
        _terms(16000, START - timedelta(days=20), START),
        _terms(18000, START, START + SECOND),  # written ahead, then replaced
        _terms(10000, START + SECOND, None),
    ]
    assert charges._in_force(versions, moment).price == price


def test_terms_of_one_second_with_nothing_after_them_still_hold() -> None:
    versions = [_terms(18000, START, START + SECOND)]
    assert charges._in_force(versions, START).price == 18000
