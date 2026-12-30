"""A right's level is what its module says; a name tells only what can mean
nothing else."""

from __future__ import annotations

import pytest
from dotmac_kernel.permissions import PermissionSpec, level_of


@pytest.mark.parametrize(
    ("code", "level"),
    [
        ("area.thing.read", "see"),
        ("area.thing.export", "out"),
        ("area.thing.import", "in"),
        ("area.thing.approve", ""),
        ("area.thing.pay", ""),
        ("area.thing.manage", ""),
    ],
)
def test_a_name_tells_only_what_can_mean_nothing_else(code: str, level: str) -> None:
    assert level_of(PermissionSpec(code)) == level


def test_the_module_says_the_rest_and_only_a_known_level() -> None:
    assert level_of(PermissionSpec("area.thing.pay", level="approve")) == "approve"
    with pytest.raises(ValueError):
        PermissionSpec("area.thing.pay", level="everything")
