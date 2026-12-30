"""A shared figure is restated only where it really changed. Written new, not
run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import figure_share


def _row(value="100", currency="NGN"):
    return SimpleNamespace(
        value=value,
        earlier=None,
        currency=currency,
        left_out=None,
        said_value=value,
        said_currency=currency,
        said_earlier=None,
    )


def _say(row, value, currency="NGN"):
    figure_share._keep(
        SimpleNamespace(get=lambda *a, **k: row),
        uuid4(),
        "accounting.assets",
        date(2026, 10, 1),
        date(2026, 12, 31),
        {
            "value": value,
            "currency": currency if value is not None else None,
            "left_out": None if value is not None else "being changed",
        },
    )
    return row.value, row.earlier


@pytest.mark.parametrize("again", ["100", "100.00"])
def test_opened_and_closed_unchanged_is_not_restated(again) -> None:
    row = _row()

    assert _say(row, None) == (None, None)
    assert _say(row, again) == (again, None)


def test_a_change_after_being_without_is_restated() -> None:
    row = _row()
    _say(row, None)

    assert _say(row, "110") == ("110", "100")
    _say(row, None)
    assert _say(row, "110") == ("110", "100")  # what stood before still does


def test_another_currency_is_a_change_and_says_the_old_one() -> None:
    assert _say(_row(), "100", "USD") == ("100", "100 NGN")
