"""Campaigns on a date of each person (not run)."""

from __future__ import annotations

from datetime import date

import pytest
from dotmac_campaigns import dated
from dotmac_campaigns.settings import DATE_LATE_DAYS, LEAP_DAY
from dotmac_party import dates


def test_so_many_days_after_and_before() -> None:
    assert dates.event_day(date(2027, 3, 10), 3) == date(2027, 3, 7)
    assert dates.event_day(date(2027, 3, 10), -30) == date(2027, 4, 9)


def test_years_are_whole_numbers_from_one() -> None:
    assert dated.years_of("1, 5,10") == {1, 5, 10}
    assert dated.years_of(None) == frozenset()
    with pytest.raises(ValueError):
        dated.years_of("0")


def test_the_birthday_is_private_and_late_days_start_at_two() -> None:
    assert dates.DATES["birthday"].private
    assert "died" in dates.LEAVES
    assert DATE_LATE_DAYS.default == 2
    assert LEAP_DAY.default == "feb28"


def test_a_campaign_fails_after_so_many_refusals() -> None:
    from dotmac_campaigns.settings import FAIL_AFTER

    assert FAIL_AFTER.default == 20
