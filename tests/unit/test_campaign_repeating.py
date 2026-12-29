"""When a repeating campaign goes out again. New tests, unrun."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from dotmac_campaigns.repeating import occurrence


@pytest.mark.parametrize(
    "every,count,found",
    [
        ("day", 1, datetime(2026, 2, 1, 9, tzinfo=UTC)),
        ("week", 2, datetime(2026, 2, 14, 9, tzinfo=UTC)),
        ("month", 1, datetime(2026, 2, 28, 9, tzinfo=UTC)),
        # counted from the first time, so a short month does not move the rest
        ("month", 2, datetime(2026, 3, 31, 9, tzinfo=UTC)),
        ("month", 12, datetime(2027, 1, 31, 9, tzinfo=UTC)),
    ],
)
def test_the_times_counted_from_the_first(
    every: str, count: int, found: datetime
) -> None:
    anchor = datetime(2026, 1, 31, 9, tzinfo=UTC)
    assert occurrence(anchor, every, count, None) == found


def test_the_clock_time_holds_across_a_clock_change() -> None:
    anchor = datetime(2026, 3, 28, 8, tzinfo=UTC)  # 09:00 in Berlin
    assert occurrence(anchor, "day", 1, "Europe/Berlin") == datetime(
        2026, 3, 29, 7, tzinfo=UTC
    )


def test_an_unknown_rhythm_is_refused() -> None:
    with pytest.raises(ValueError):
        occurrence(datetime(2026, 1, 1, tzinfo=UTC), "year", 1, None)
