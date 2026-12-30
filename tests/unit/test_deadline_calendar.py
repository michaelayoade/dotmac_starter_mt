"""Deadlines count the calendar's hours; round the clock where none is put in."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from dotmac_kernel.work_calendar import WorkCalendar
from dotmac_response_obligations.counting import after, seconds_between

_OFFICE = WorkCalendar(
    code="office",
    working_weekdays=frozenset(range(5)),
    day_start=9 * 60,
    day_end=17 * 60,
    days_off=frozenset(),
    zone=ZoneInfo("UTC"),
)
_FRIDAY_AFTERNOON = datetime(2031, 3, 7, 16, tzinfo=UTC)


def test_two_hours_from_friday_afternoon_end_on_monday_morning() -> None:
    due = after(_OFFICE, _FRIDAY_AFTERNOON, 7200)
    assert due == datetime(2031, 3, 10, 10, tzinfo=UTC)
    assert seconds_between(_OFFICE, _FRIDAY_AFTERNOON, due) == 7200


def test_without_a_calendar_the_clock_runs_on() -> None:
    assert after(None, _FRIDAY_AFTERNOON, 7200) == _FRIDAY_AFTERNOON + timedelta(
        hours=2
    )
