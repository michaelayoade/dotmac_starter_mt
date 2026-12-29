"""A month's salaries where the company has switched 'a second person is needed' on: the
first is refused their own, a second one approves. A file of its own, for its
own database. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast
from tests.scenarios.test_salaries_to_bank import _month

__all__ = ["app_key"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_with_a_second_person_needed(cast: Cast, app_key: None) -> None:
    _month(cast, second=True)
