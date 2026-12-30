"""The day on a statement's page."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from dotmac_banking.day_view import NO_BALANCE, day_balance, day_totals

_DAY = date(2026, 3, 2)


def _statement(ref: str, closing: str | None, end: date = _DAY) -> SimpleNamespace:
    return SimpleNamespace(
        statement_ref=ref,
        period_end=end,
        closing_balance=None if closing is None else Decimal(closing),
        created_at=datetime(2026, 3, 3, tzinfo=UTC),
    )


def test_a_day_counts_what_came_in_and_what_went_out() -> None:
    lines = [
        SimpleNamespace(direction="credit", amount=Decimal("5")),
        SimpleNamespace(direction="credit", amount=Decimal("7")),
        SimpleNamespace(direction="debit", amount=Decimal("2")),
    ]
    assert day_totals(lines) == (2, Decimal("12"), 1, Decimal("2"))


def test_the_balance_is_the_one_the_bank_s_file_gives_for_that_day() -> None:
    found = [_statement("march", "100")]
    assert "100" in day_balance(found, _DAY, "feed:")


def test_the_feed_and_another_day_give_no_balance() -> None:
    found = [
        _statement("feed:1", "100"),
        _statement("march", "90", date(2026, 3, 31)),
        _statement("april", None),
    ]
    assert day_balance(found, _DAY, "feed:") == NO_BALANCE
