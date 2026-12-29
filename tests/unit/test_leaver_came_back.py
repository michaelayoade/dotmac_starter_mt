"""A leaver's claim may be handed in for them only where it came back by itself:
sent back or expired, not an approval somebody ended on purpose (D-1016)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import leaver_returns


def _last(reason: str | None) -> SimpleNamespace:
    row = SimpleNamespace(from_status="submitted", to_status="draft", reason=reason)
    return SimpleNamespace(execute=lambda *_: SimpleNamespace(first=lambda: row))


@pytest.mark.parametrize(
    ("reason", "came"),
    [
        ("Sent back: redo", True),
        ("approval sent_back: redo", True),
        ("Not decided within 30 days.", True),
        ("approval cancelled: Sent back: I stop this", False),
        (None, False),
    ],
)
def test_only_a_send_back_or_an_expiry_counts(reason: str | None, came: bool) -> None:
    db = _last(reason)
    assert leaver_returns.came_back(db, uuid4(), uuid4()) is came  # type: ignore[arg-type]
