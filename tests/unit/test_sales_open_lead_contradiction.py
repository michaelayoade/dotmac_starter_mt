"""An entry joins an open lead only where nothing given contradicts the person."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_sales import intake

_HELD = [("email", "made.up@example.test"), ("phone", "+2348000000001")]


@pytest.mark.parametrize(
    ("reach", "differs"),
    [
        ([("email", "made.up@example.test")], False),
        (_HELD, False),
        ([("email", "made.up@example.test"), ("phone", "+2348000000002")], True),
        ([("email", "other@example.test"), ("phone", "+2348000000001")], True),
    ],
)
def test_contradiction(reach: list[tuple[str, str]], differs: bool) -> None:
    db = SimpleNamespace(execute=lambda _query: _HELD)
    assert intake._contradicts(db, uuid4(), uuid4(), reach) is differs  # type: ignore[arg-type]
