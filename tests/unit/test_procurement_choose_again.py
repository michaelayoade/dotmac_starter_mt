"""Choosing a quote again keeps the earlier choice."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_procurement import vendor_work

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)


def test_the_earlier_choice_is_set_aside_not_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chosen = SimpleNamespace(set_aside_at=None)
    db = SimpleNamespace(scalars=lambda *_: [])
    monkeypatch.setattr(vendor_work, "_session", lambda row: db)
    monkeypatch.setattr(vendor_work, "_evaluation", lambda *_: chosen)
    monkeypatch.setattr(vendor_work, "_say", lambda *a, **k: None)

    vendor_work._again(
        SimpleNamespace(actor_id="a"),
        SimpleNamespace(tenant_id=None, id=None),
        SimpleNamespace(reason="too dear"),
        NOW,
    )

    # ``db`` has no delete: reaching it would fail
    assert chosen.set_aside_at == NOW
