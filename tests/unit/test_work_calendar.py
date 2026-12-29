"""The company calendar: what counts, moving off a day off, working hours."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.work_calendar import WorkCalendar

LAGOS = ZoneInfo("Africa/Lagos")


def _office(**off: frozenset[date]) -> WorkCalendar:
    return WorkCalendar(
        "office",
        frozenset(range(5)),
        9 * 60,
        17 * 60,
        off.get("days_off", frozenset()),
        LAGOS,
    )


def test_a_date_moves_off_a_day_off() -> None:
    calendar = _office(days_off=frozenset({date(2026, 6, 12)}))
    sunday = date(2026, 6, 14)
    assert calendar.move(sunday, "before") == date(2026, 6, 11)
    assert calendar.move(sunday, "after") == date(2026, 6, 15)
    assert calendar.move(sunday, "unchanged") == sunday
    assert calendar.add_working_days(date(2026, 6, 10), 2) == date(2026, 6, 15)
    assert calendar.working_days(date(2026, 6, 11), date(2026, 6, 15)) == [
        date(2026, 6, 11),
        date(2026, 6, 15),
    ]


def test_only_the_hours_of_working_days_count() -> None:
    calendar = _office()
    friday = datetime(2026, 6, 12, 15, 0, tzinfo=LAGOS)
    monday = datetime(2026, 6, 15, 11, 0, tzinfo=LAGOS)
    assert calendar.hours_between(friday, monday) == 4.0
    assert calendar.add_hours(friday, 4) == monday
    assert calendar.add_hours(friday, 2) == datetime(2026, 6, 12, 17, tzinfo=LAGOS)
    # 08:00 UTC is opening time in Lagos
    assert calendar.add_hours(datetime(2026, 6, 15, 8, tzinfo=UTC), 0) == datetime(
        2026, 6, 15, 8, tzinfo=UTC
    )


def test_round_the_clock_counts_everything() -> None:
    all_day = WorkCalendar("all", frozenset(range(7)), 0, 1440, frozenset(), LAGOS)
    start = datetime(2026, 6, 13, 23, tzinfo=LAGOS)
    assert all_day.add_hours(start, 3) == datetime(2026, 6, 14, 2, tzinfo=LAGOS)


def test_a_calendar_with_no_working_day_does_not_loop() -> None:
    never = WorkCalendar("never", frozenset(), 0, 1440, frozenset(), LAGOS)
    with pytest.raises(ValueError, match="no working day"):
        never.move(date(2026, 6, 14), "after")
