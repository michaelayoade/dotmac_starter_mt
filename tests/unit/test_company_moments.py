"""A date and time is typed and read in the company's zone, saved as a moment.
Not yet run."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.display import moment_of, typed_moment

LAGOS = ZoneInfo("Africa/Lagos")


def test_a_typed_time_is_the_company_time() -> None:
    assert moment_of("2026-03-01T09:00", LAGOS) == datetime(2026, 3, 1, 8, tzinfo=UTC)


def test_a_time_with_its_offset_keeps_it() -> None:
    said = moment_of("2026-03-01T09:00+00:00", LAGOS)
    assert said == datetime(2026, 3, 1, 9, tzinfo=UTC)


def test_a_form_shows_the_company_time() -> None:
    stored = datetime(2026, 3, 1, 8, tzinfo=UTC)
    assert typed_moment(stored, LAGOS) == "2026-03-01T09:00"


def test_a_day_alone_is_not_a_moment() -> None:
    with pytest.raises(ValueError):
        moment_of("2026-03-01", LAGOS)
