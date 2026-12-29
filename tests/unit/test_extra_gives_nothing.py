"""An extra that is not faster than the plan is said to give nothing."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_subscriptions.speeds import gives_no_speed


def _speed(down=None, up=None, committed=None):
    return SimpleNamespace(
        down_kbps=down,
        up_kbps=up,
        committed_down_kbps=committed,
        committed_up_kbps=None,
    )


@pytest.mark.parametrize(
    ("extra", "plan", "nothing"),
    [
        (_speed(10000, 10000), _speed(50000, 10000), True),
        (_speed(50000, 10000), _speed(50000, 10000), True),
        (_speed(100000, 10000), _speed(50000, 10000), False),
        (_speed(50000, 10000, committed=20000), _speed(50000, 10000), False),
        (_speed(), _speed(50000, 10000), False),
        (_speed(10000), _speed(), False),
    ],
)
def test_only_a_speed_above_the_plans_gives_something(extra, plan, nothing) -> None:
    assert gives_no_speed(extra, plan) is nothing
