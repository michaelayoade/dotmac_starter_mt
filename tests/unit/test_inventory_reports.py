"""Age of stock: what is on hand is the newest of what came in. Not run."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_inventory.reports import _aged


@pytest.mark.parametrize(
    ("held", "received", "ages"),
    [
        (10, (4, 4, 30), (4, 0, 6, 0)),
        (10, (25, 30, 30), (10, 0, 0, 0)),
        (10, (0, 0, 0), (0, 0, 0, 10)),
        (0, (5, 5, 5), (0, 0, 0, 0)),
    ],
)
def test_the_ages_add_up_to_what_is_held(held, received, ages) -> None:
    found = _aged(Decimal(held), [Decimal(x) for x in received])
    assert found == [Decimal(x) for x in ages]
    assert sum(found) == held
