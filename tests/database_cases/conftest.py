"""One database per case file, one company of its own per case."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.database_cases.shared import new_company
from tests.scenarios.people import Cast
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)


@pytest.fixture
def cast(database: dict[str, str]) -> Iterator[Cast]:  # noqa: F811
    """A company nobody else has touched: no case reads what another left."""
    made = new_company(database)
    yield made
    made.close()
