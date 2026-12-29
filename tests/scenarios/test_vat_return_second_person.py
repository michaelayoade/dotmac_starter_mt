"""A VAT return where the company has switched 'a second person is needed' on: the
first is refused their own, a second one approves. A file of its own, for its
own database. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.people import Cast
from tests.scenarios.test_vat_return import _walk


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E32")
def test_with_a_second_person_needed(cast: Cast) -> None:
    _walk(cast, second=True)
