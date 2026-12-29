"""Filing periods come by the calendar from the day a layout says."""

from __future__ import annotations

from datetime import date

from dotmac_tax.periods import periods


def test_months_run_from_the_start_month_to_the_running_one() -> None:
    found = periods("month", date(2027, 1, 20), date(2027, 3, 5))
    assert found == [
        (date(2027, 1, 1), date(2027, 1, 31)),
        (date(2027, 2, 1), date(2027, 2, 28)),
        (date(2027, 3, 1), date(2027, 3, 31)),
    ]


def test_quarters_and_years_are_the_calendars() -> None:
    assert periods("quarter", date(2027, 5, 9), date(2027, 7, 1)) == [
        (date(2027, 4, 1), date(2027, 6, 30)),
        (date(2027, 7, 1), date(2027, 9, 30)),
    ]
    assert periods("year", date(2027, 11, 30), date(2027, 12, 31)) == [
        (date(2027, 1, 1), date(2027, 12, 31))
    ]


def test_nothing_before_the_start() -> None:
    assert periods("month", date(2027, 5, 1), date(2027, 4, 30)) == []
