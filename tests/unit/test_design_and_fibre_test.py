"""A test passes by the company's weakest power; a design is issued from review."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_fiber_plant.definitions import DESIGN
from dotmac_fiber_plant.installs import passes


@pytest.mark.parametrize(
    ("power", "passed"),
    [(Decimal("-20"), True), (Decimal("-27"), True), (Decimal("-30"), False)],
)
def test_a_reading_passes_or_not(power, passed):
    assert passes(power, -27) is passed


def test_no_reading_does_not_pass():
    assert not passes(None, -27)


def test_the_design_has_its_four_moves():
    assert DESIGN.data.code
