"""Saved steps press the conversation's own actions, each once (written, not
run)."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inbox.screens import ports, saved_steps
from dotmac_kernel.lists import ActionRefused


def _world(monkeypatch, **held):
    tenant = uuid4()
    said = {
        "tenant_id": tenant,
        "active": True,
        "labels": None,
        "priority": None,
        "answer_id": None,
        "team": None,
        "closing": None,
        **held,
    }
    steps = SimpleNamespace(**said)
    pressed: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        saved_steps,
        "carry_out",
        lambda ctx, model, code, record, *, key, values: pressed.append((code, values)),
    )
    monkeypatch.setattr(saved_steps, "conflict_savepoint", lambda db: nullcontext())
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: steps), tenant_id=tenant, key="k"
    )
    return ctx, pressed


def test_each_part_is_the_records_own_action_and_closing_is_last(monkeypatch) -> None:
    answer = uuid4()
    ctx, pressed = _world(
        monkeypatch, closing="resolve", labels="billing", answer_id=answer
    )
    saved_steps.do(ctx, uuid4(), {"steps": str(uuid4())})
    assert [code for code, _ in pressed] == ["labels", "reply", "resolve"]
    assert pressed[1][1]["answer"] == str(answer)


def test_a_team_that_is_not_there_presses_nothing(monkeypatch) -> None:
    ctx, pressed = _world(monkeypatch, team="Nobody", labels="x")
    monkeypatch.setattr(
        ports, "assignment_port", lambda: SimpleNamespace(queues=lambda ctx: [])
    )
    with pytest.raises(ActionRefused):
        saved_steps.do(ctx, uuid4(), {"steps": str(uuid4())})
    assert pressed == []


def test_steps_switched_off_are_gone(monkeypatch) -> None:
    ctx, pressed = _world(monkeypatch, active=False, labels="x")
    with pytest.raises(ActionRefused):
        saved_steps.do(ctx, uuid4(), {"steps": str(uuid4())})
    assert pressed == []
