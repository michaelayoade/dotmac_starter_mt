"""A half setup is said, channels are fixed per process, and who leaves a queue
keeps none of its work (written, not run)."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox import channels
from dotmac_inbox_operations.contracts import Conflict, MemberKind
from dotmac_inbox_operations.screens import assignment, due, members
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_support_flows import standard


def test_no_flow_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(standard, "_installed", [])
    monkeypatch.setattr(standard, "_asked", [])
    ran = standard.run_due_job(None, None, SimpleNamespace(tenant_id=uuid4()))
    assert ran.counters == {"no_flow": 1}


def test_a_half_setup_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list = []
    monkeypatch.setattr(standard, "_installed", [])
    monkeypatch.setattr(standard, "_asked", [object()])
    monkeypatch.setattr(standard, "install", tried.append)
    standard.run_due_job(None, None, SimpleNamespace(tenant_id=uuid4()))
    assert len(tried) == 1


def test_a_second_channel_fallback_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(channels, "_FALLBACK", [])

    def first(code: str) -> None:
        return None

    channels.install_channel_fallback(first)
    channels.install_channel_fallback(first)
    with pytest.raises(RuntimeError):
        channels.install_channel_fallback(lambda code: None)


def test_who_is_in_the_queue_today_keeps_the_conversation() -> None:
    row = SimpleNamespace(queue_id=uuid4(), agent_reference=str(uuid4()))
    given = assignment.give_back(
        None, uuid4(), [row], lambda q, p: True, datetime.now(UTC)
    )
    assert given == []


def test_a_team_nobody_can_answer_for_takes_nothing_from_anybody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workforce switched off: not knowing is not "no"."""
    monkeypatch.setattr(members, "_teams", lambda: ())
    db = SimpleNamespace(scalars=lambda _query: [MemberKind.TEAM])
    assert members.cannot_say(db, uuid4(), uuid4())
    monkeypatch.setattr(members, "_active", stand_in(members._active, lambda *_: True))
    monkeypatch.setattr(members, "open_to", stand_in(members.open_to, lambda *_: False))
    assert members.keeps(db, uuid4(), uuid4(), uuid4())
    assert not members.in_queue(db, uuid4(), uuid4(), uuid4())


def test_one_hand_back_that_cannot_be_done_leaves_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = []

    def one(_db, _tenant, row, *_args) -> None:
        if row.stuck:
            raise Conflict("inbox queue was not found or is inactive")
        done.append(row)

    monkeypatch.setattr(assignment, "_give_back", one)
    monkeypatch.setattr(assignment, "conflict_savepoint", lambda _db: nullcontext())
    rows = [
        SimpleNamespace(
            stuck=stuck,
            queue_id=uuid4(),
            agent_reference=str(uuid4()),
            conversation_reference=str(uuid4()),
        )
        for stuck in (True, False)
    ]
    db = SimpleNamespace(scalar=lambda _query: "open")
    given = assignment.give_back(
        db, uuid4(), rows, lambda _q, _p: False, datetime.now(UTC)
    )
    assert given == done == [rows[1]]


def test_each_person_is_told_once_with_the_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    leaver, stays, queue = uuid4(), uuid4(), uuid4()
    rows = [
        SimpleNamespace(agent_reference=str(leaver), queue_id=queue) for _ in range(3)
    ]
    told: list = []
    monkeypatch.setattr(due, "held_from", stand_in(due.held_from, lambda *_: rows))
    monkeypatch.setattr(due, "give_back", stand_in(due.give_back, lambda *_: rows))
    monkeypatch.setattr(
        due, "staff", stand_in(due.staff, lambda *_: [(leaver, "a"), (stays, "b")])
    )
    monkeypatch.setattr(due, "in_queue", lambda _d, _t, _q, p: p == stays)
    monkeypatch.setattr(
        due,
        "tell_handed_back",
        stand_in(due.tell_handed_back, lambda *a: told.append(a[2])),
    )
    assert due.hand_back(None, uuid4(), datetime.now(UTC)) == 3
    assert told == [{leaver: 3, stays: 3}]
