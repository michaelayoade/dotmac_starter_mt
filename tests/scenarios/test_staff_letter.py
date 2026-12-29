"""A letter is written once, published, and made for a member of staff.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.people import Cast
from tests.scenarios.test_new_employee import _walk, make_a_letter


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J63")
def test_a_letter_is_made_for_a_person(cast: Cast) -> None:
    _walk(cast, after_pay=make_a_letter)
