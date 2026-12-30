"""What nobody presses on a waiting charge: a queued, declared step.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import waiting
from dotmac_money_flows.invoice_setup import (
    WAITING_SYSTEM,
    WaitingCharge,
    WaitingStatus,
)


def _queued(monkeypatch) -> list:
    asked: list = []
    monkeypatch.setattr(
        "dotmac_durable_timers.enqueue_task",
        lambda db, **said: asked.append(said["args"]),
    )
    return asked


@pytest.mark.parametrize(
    ("close", "step"),
    [(waiting.charged, "charged"), (waiting.withdrawn, "withdraw")],
)
def test_closing_queues_the_declared_step(monkeypatch, close, step) -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        status=WaitingStatus.waiting,
        tried_at=None,
    )
    monkeypatch.setattr(waiting, "_row", stand_in(waiting._row, lambda *a, **k: row))
    asked = _queued(monkeypatch)
    close(SimpleNamespace(flush=lambda: None), row.tenant_id, None)
    assert [(a.step, a.was) for a in asked] == [(step, "waiting")]
    assert row.status == WaitingStatus.waiting  # only the task moves it


@pytest.mark.parametrize(
    ("status", "step", "was", "carried"),
    [
        ("waiting", "charged", "waiting", True),
        ("charged", "charged", "waiting", False),  # taken already
        ("charged", "lapse", "waiting", False),  # invoiced meanwhile
        ("never", "wait_again", "never", True),
        ("stopped", "withdraw", "waiting", False),
    ],
)
def test_the_task_takes_a_step_only_where_it_still_stands(
    monkeypatch, status, step, was, carried
) -> None:
    tenant = uuid.uuid4()
    row = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=tenant, status=status, tried_at=None
    )
    done: list = []
    monkeypatch.setattr(waiting, "running_job", lambda: "money_flows.waiting_step")
    monkeypatch.setattr(waiting, "carry_out", lambda *a, **k: done.append(a[2]))
    waiting.take_step(
        SimpleNamespace(get=lambda *a: row, scalar=lambda *a: None),
        waiting.StepArgs(waiting_id=row.id, step=step, was=was, asked=uuid.uuid4()),
        SimpleNamespace(tenant_id=tenant),
    )
    assert done == ([step] if carried else [])


def test_no_person_holds_the_steps_nobody_presses() -> None:
    steps = {a.code: a for a in WaitingCharge.__kind__.lifecycle.actions}
    for code in ("charged", "withdraw", "lapse", "wait_again"):
        assert steps[code].right == WAITING_SYSTEM and not steps[code].follows
    assert not WaitingCharge.__kind__.lifecycle.may_start


def test_a_step_asked_before_the_charge_was_tried_again_is_dropped(
    monkeypatch,
) -> None:
    tenant = uuid.uuid4()
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=tenant,
        status="waiting",
        tried_at=datetime(2027, 1, 2, tzinfo=UTC),
    )
    done: list = []
    monkeypatch.setattr(waiting, "running_job", lambda: "money_flows.waiting_step")
    monkeypatch.setattr(waiting, "carry_out", lambda *a, **k: done.append(a[2]))
    waiting.take_step(
        SimpleNamespace(get=lambda *a: row, scalar=lambda *a: None),
        waiting.StepArgs(
            waiting_id=row.id,
            step="charged",
            was="waiting",
            asked=uuid.uuid4(),
            tried_at=datetime(2027, 1, 1, tzinfo=UTC),
        ),
        SimpleNamespace(tenant_id=tenant),
    )
    assert done == []
