"""D-738: the days a payslip was worked out on are compared exactly. Not run."""

from __future__ import annotations

import pytest
from dotmac_payroll import pay

_FULL = "31 calendar days; employed 31"


@pytest.mark.parametrize(
    ("said", "now", "same"),
    [
        (_FULL, _FULL, True),
        # unpaid leave cancelled after the run was worked out
        (f"{_FULL}; unpaid 2 (leave 0a1b2c3d)", _FULL, False),
        # left on the 3rd: not the month
        (_FULL, "31 calendar days; employed 3", False),
        (f"{_FULL}; absent 1 days, not paid", _FULL, True),
        (f"{_FULL}; unused leave: 2 days, not paid by setting", _FULL, True),
        (f"{_FULL}; a loan instalment is due: no component", _FULL, True),
        (f"{_FULL}; 2 days of leave approved to be paid: none", _FULL, True),
    ],
)
def test_the_days_part_is_compared_exactly(said: str, now: str, same: bool) -> None:
    assert pay._same_days(said, now) is same
