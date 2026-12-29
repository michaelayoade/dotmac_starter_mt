"""Read marks are each person's own (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox.screens import unread
from dotmac_kernel.testing.stand_ins import stand_in

_NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


@pytest.fixture
def marks(monkeypatch):
    made = SimpleNamespace(state=None, read=[])
    made.ctx = SimpleNamespace(
        db=SimpleNamespace(),
        tenant_id=uuid4(),
        actor=SimpleNamespace(id=uuid4()),
        now=_NOW,
    )
    monkeypatch.setattr(
        unread, "_state", stand_in(unread._state, lambda *a: made.state)
    )
    monkeypatch.setattr(
        unread,
        "mark_conversation_read",
        stand_in(unread.mark_conversation_read, lambda db, **k: made.read.append(k)),
    )
    monkeypatch.setattr(
        unread, "conflict_savepoint", lambda db: __import__("contextlib").nullcontext()
    )
    return made


def test_opening_marks_it_read_for_the_person(marks) -> None:
    record = uuid4()
    unread.opened(marks.ctx, record)
    assert [(k["conversation_id"], k["actor_id"]) for k in marks.read] == [
        (record, marks.ctx.actor.id)
    ]


def test_the_page_the_press_comes_back_to_does_not_read_it_again(marks) -> None:
    marks.state = SimpleNamespace(last_read_at=unread._HELD, updated_at=_NOW)
    unread.opened(marks.ctx, uuid4())
    assert marks.read == []
    marks.ctx.now = _NOW + timedelta(minutes=5)
    unread.opened(marks.ctx, uuid4())
    assert len(marks.read) == 1


def test_only_one_value_of_the_filter(marks) -> None:
    with pytest.raises(ValueError):
        unread.of_mine(SimpleNamespace(tenant_id=uuid4()), "no", uuid4())
