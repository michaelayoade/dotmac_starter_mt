"""A claim in another currency, paid at another day's rate: the cost stays at
the claim's rate, the money goes at the day's, and the difference is booked. A
file of its own, for its own database. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.people import Cast
from tests.scenarios.test_expense_claim import _walk


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E65", "E66")
def test_a_foreign_claim_paid_at_another_rate(cast: Cast) -> None:
    _walk(cast, secondary=True, foreign=True)
