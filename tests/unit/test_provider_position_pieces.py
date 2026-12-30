"""However many payments a provider has, no question holds more than 5,000 of
them (D-1189). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import provider_position


@pytest.mark.parametrize(
    "asked",
    [provider_position.settlements_in_a_bank, provider_position.settlements_recorded],
)
def test_payments_are_asked_in_pieces(asked) -> None:
    keys = [f"k{n}" for n in range(70_001)]
    sizes: list[int] = []

    def scalars(statement):
        piece = next(
            v for v in statement.compile().params.values() if isinstance(v, list)
        )
        sizes.append(len(piece))
        return piece

    found = asked(SimpleNamespace(scalars=scalars), uuid4(), "payments:x", keys)

    assert found == frozenset(keys)
    assert len(sizes) == 15 and max(sizes) == 5000
