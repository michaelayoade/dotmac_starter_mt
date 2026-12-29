"""A claim without the receipt its category asks for is refused at hand-in:
it stays a draft and nobody is asked. A file of its own, for its own database.
Written new, not run.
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


@pytest.mark.journey("E65")
def test_a_claim_without_its_receipt_is_refused(cast: Cast) -> None:
    _walk(cast, secondary=True, receipt=False)
