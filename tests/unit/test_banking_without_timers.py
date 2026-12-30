"""Banking notes money through durable timers, which ``tax_bank`` binds (M3)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import paid_out
from dotmac_kernel.exceptions import ConflictError


def test_a_note_is_never_skipped_where_no_timers_are_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paid_out, "_TIMERS", {})
    monkeypatch.setattr(paid_out, "_noting", lambda: True)
    claim = SimpleNamespace(note_ref="paid_out:1", way="file")
    with pytest.raises(ConflictError):
        paid_out.settle_note(SimpleNamespace(), claim, None, "back", None)
    claim = SimpleNamespace(note_ref=None, way="file")
    with pytest.raises(ConflictError):
        paid_out.write_note(
            SimpleNamespace(),
            claim,
            uuid4(),
            day=None,
            amount=None,
            words="",
            reference="",
        )
    assert claim.note_ref is None
    assert paid_out.task_waiting(None, uuid4(), "banking:x", "lane") is False


def test_a_held_note_is_read_without_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paid_out, "_TIMERS", {})
    monkeypatch.setattr(paid_out, "noted", lambda db, tenant_id, ref: None)
    assert paid_out.note_held(None, uuid4(), "paid_out:1") is None
