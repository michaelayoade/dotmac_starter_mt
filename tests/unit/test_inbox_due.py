"""Timed inbox work: a reply that may not go is kept and says why."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox.screens import commands, due
from dotmac_inbox.screens.definitions import LaterStatus
from dotmac_kernel.testing.stand_ins import stand_in

_NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


def _database(row, conversation):
    return SimpleNamespace(
        scalars=lambda _query: SimpleNamespace(all=lambda: [row]),
        get=lambda *_args, **_kwargs: conversation,
        flush=lambda: None,
    )


def _step(db, tenant_id, now, row, code) -> None:
    row.status = code


def _waiting():
    return SimpleNamespace(
        conversation_id=uuid4(),
        status=LaterStatus.WAITING.value,
        problem="",
        body="hello",
        id=uuid4(),
        author_id=None,
    )


def test_nothing_is_sent_into_a_resolved_conversation(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        commands,
        "send_reply",
        stand_in(commands.send_reply, lambda *a, **k: sent.append("x")),
    )
    monkeypatch.setattr(due, "_settled", _step)
    row = _waiting()
    db = _database(row, SimpleNamespace(status="resolved"))
    assert due.send_due(db, uuid4(), _NOW) == 0
    assert row.status == LaterStatus.NOT_SENT.value and row.problem
    assert sent == []


def test_the_channel_window_holds_at_the_time_of_sending(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        commands,
        "send_reply",
        stand_in(commands.send_reply, lambda *a, **k: sent.append("x")),
    )
    monkeypatch.setattr(
        commands, "why_not", stand_in(commands.why_not, lambda *a: "window")
    )
    monkeypatch.setattr(due, "_settled", _step)
    row = _waiting()
    db = _database(row, SimpleNamespace(status="open"))
    assert due.send_due(db, uuid4(), _NOW) == 0
    assert row.status == LaterStatus.NOT_SENT.value and sent == []


def test_the_job_takes_the_replys_own_step(monkeypatch) -> None:
    taken = []
    monkeypatch.setattr(due, "running_job", lambda: "inbox.due")
    monkeypatch.setattr(
        due,
        "carry_out",
        lambda ctx, model, code, record_id, *, key: taken.append(
            (ctx.actor_id, code, record_id, key.kind)
        ),
    )
    row = _waiting()
    due._settled(SimpleNamespace(), uuid4(), _NOW, row, "sent")
    assert taken == [("inbox.due", "sent", row.id, "job")]
