"""A company of one person: the secondary approver off and own approval on, so
that one person claims, approves with a reason and pays. A file of its own, for
its own database. Written new, not run.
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


@pytest.mark.journey("E66")
def test_one_person_does_it_all(cast: Cast) -> None:
    _walk(cast, secondary=False, alone=True)
