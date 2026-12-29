"""Counters restart, reports come out of order, days are the company's."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from dotmac_usage.counting import day_of, deltas


def test_a_counter_that_went_back_counts_only_above_the_highest() -> None:
    totals = [(100, 10), (250, 30), (40, 5), (260, 31)]
    assert deltas(totals) == [(100, 10), (150, 20), (0, 0), (10, 1)]


def test_the_day_is_taken_in_the_company_time_zone() -> None:
    late = datetime(2030, 1, 1, 23, 30, tzinfo=UTC)
    assert day_of(late, ZoneInfo("Africa/Lagos")) == date(2030, 1, 2)
    assert day_of(late, ZoneInfo("UTC")) == date(2030, 1, 1)
