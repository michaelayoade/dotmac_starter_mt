"""The company calendar as records: times as typed, and nothing deleted."""

from __future__ import annotations

import pytest
from dotmac_kernel.calendar_web import calendar_module, minutes


def test_a_time_is_read_as_minutes() -> None:
    assert (minutes("09:30"), minutes(" 24:00 ")) == (570, 1440)
    for wrong in ("", "9", "09:75", "nine"):
        with pytest.raises(ValueError):
            minutes(wrong)


def test_it_has_its_two_lists() -> None:
    assert len(calendar_module().lists) == 2
