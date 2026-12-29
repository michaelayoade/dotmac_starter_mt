"""What a team asks before closing: nothing until it says so (written, not
run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox import service
from dotmac_inbox.lifecycle import Status
from dotmac_inbox.screens import commands, ports
from dotmac_kernel.testing.stand_ins import stand_in


def _team(monkeypatch, words=(), tag=False, record=False):
    port = SimpleNamespace(closing=lambda db, t, c: (list(words), tag, record))
    monkeypatch.setattr(ports, "assignment_port", lambda: port)
    ctx = SimpleNamespace(db=SimpleNamespace(scalar=lambda q: None), tenant_id=uuid4())
    row = SimpleNamespace(id=uuid4(), outcome=None, tags=None, labelled_at=None)
    return ctx, row


def test_a_team_that_asks_nothing_closes_at_once(monkeypatch) -> None:
    assert commands._closing_needs(*_team(monkeypatch)) is None


def test_each_thing_asked_is_missing_until_it_is_there(monkeypatch) -> None:
    ctx, row = _team(monkeypatch, words=("Solved", "Sold"), tag=True, record=True)
    made: list[bool] = []
    monkeypatch.setattr(
        commands, "_made", stand_in(commands._made, lambda *a: bool(made))
    )
    assert commands._closing_needs(ctx, row) == "needs_outcome"
    row.outcome = "Sold"
    assert commands._closing_needs(ctx, row) == "needs_tag"
    row.tags = ["billing"]
    assert commands._closing_needs(ctx, row) == "needs_record"
    made.append(True)
    assert commands._closing_needs(ctx, row) is None


def _asked(monkeypatch, *answers):
    makers = [SimpleNamespace(target=lambda *a, said=one: said) for one in answers]
    monkeypatch.setattr(commands, "active_contributions", lambda point: makers)
    ctx = SimpleNamespace(db=SimpleNamespace(scalar=lambda q: None), tenant_id=uuid4())
    return commands._made(ctx, SimpleNamespace(id=uuid4()))


def test_any_module_that_is_on_and_made_something_counts(monkeypatch) -> None:
    assert _asked(monkeypatch, False, True)
    assert not _asked(monkeypatch, False, False)


def test_with_nobody_who_can_make_one_nothing_is_asked(monkeypatch) -> None:
    assert _asked(monkeypatch)


def test_a_reopened_conversation_loses_last_times_outcome(monkeypatch) -> None:
    row = SimpleNamespace(status="resolved", outcome="Sold")
    monkeypatch.setattr(
        service, "_conversation", stand_in(service._conversation, lambda *a: row)
    )
    service.transition_conversation_status(
        SimpleNamespace(flush=lambda: None),
        tenant_id=uuid4(),
        conversation_id=uuid4(),
        expected=Status.RESOLVED,
        requested=Status.OPEN,
        reason=None,
        occurred_at=datetime.now(UTC),
    )
    assert row.outcome is None


def test_a_label_of_an_earlier_round_does_not_answer(monkeypatch) -> None:
    ctx, row = _team(monkeypatch, tag=True)
    ctx.db.scalar = lambda q: datetime(2026, 1, 1, tzinfo=UTC)
    row.tags, row.labelled_at = ["billing"], datetime(2025, 12, 31, tzinfo=UTC)
    assert commands._closing_needs(ctx, row) == "needs_tag"
    row.labelled_at = datetime(2026, 1, 2, tzinfo=UTC)
    assert commands._closing_needs(ctx, row) is None
