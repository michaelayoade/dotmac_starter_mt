"""A staff record never moves in a merge: whoever has it is the one who stays."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_party import contracts
from dotmac_people import party_people

_KEEP, _DROP = uuid4(), uuid4()


@pytest.mark.parametrize(
    ("held", "word"),
    [
        ([], None),
        ([_KEEP], None),
        ([_DROP], contracts.KEEP_THE_OTHER),
        ([_KEEP, _DROP], contracts.BOTH_ON_STAFF),
    ],
)
def test_the_side_with_a_staff_record_stays(held, word) -> None:
    db = SimpleNamespace(scalars=lambda _query: held)

    def check() -> None:
        party_people._staff_stays(db, uuid4(), _KEEP, _DROP)  # type: ignore[arg-type]

    if word is None:
        check()
        return
    with pytest.raises(contracts.PartyMergeRefused) as refused:
        check()
    assert refused.value.why == word
