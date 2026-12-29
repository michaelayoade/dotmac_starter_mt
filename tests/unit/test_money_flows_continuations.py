"""D-565: a pass over more waiting charges than one look goes on."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import continuations, events
from dotmac_money_flows.contracts import FundedChargeStepFailed
from dotmac_money_flows.manifest import module


def test_every_continuation_has_a_listener_that_runs_a_declared_task() -> None:
    heard = {spec.event_type: spec.task for spec in module.event_handlers}
    assert set(heard) == {
        events.FUNDED_CHARGE_REEVALUATE_EVENT_TYPE,
        events.FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE,
        events.FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE,
    }
    declared = {f"money_flows:{task.code}" for task in module.tasks}
    assert set(heard.values()) <= declared


def test_the_next_page_starts_after_the_last_one_looked_at(monkeypatch) -> None:
    asked = []
    monkeypatch.setattr(
        continuations,
        "on_account_credit_changed",
        stand_in(
            continuations.on_account_credit_changed,
            lambda db, **given: asked.append(given["request"]),
        ),
    )
    monkeypatch.setattr(continuations, "charge_ports", lambda: None)
    at, last, account = datetime.now(UTC), uuid4(), uuid4()
    args = continuations.AfterCreditArgs(
        billing_account_id=account, after_created_at=at, after_id=last
    )
    db = SimpleNamespace(begin_nested=nullcontext)

    continuations.after_credit(db, args, SimpleNamespace(tenant_id=uuid4()))

    assert (asked[0].after.created_at, asked[0].after.id) == (at, last)


def test_a_refused_charge_is_set_aside_and_the_pass_is_asked_again(monkeypatch) -> None:
    refused, recorded = uuid4(), []

    def fail(db, **given):
        raise FundedChargeStepFailed(refused, "billing.money_held")

    monkeypatch.setattr(continuations, "on_account_credit_changed", fail)
    monkeypatch.setattr(continuations, "charge_ports", lambda: None)
    monkeypatch.setattr(
        continuations,
        "record_funded_charge_attention",
        stand_in(
            continuations.record_funded_charge_attention,
            lambda db, **given: recorded.append(given),
        ),
    )
    args = continuations.AfterCreditArgs(billing_account_id=uuid4())
    db = SimpleNamespace(begin_nested=nullcontext)

    continuations.after_credit(db, args, SimpleNamespace(tenant_id=uuid4()))

    assert recorded[0]["instance_id"] == refused
    assert recorded[0]["continue_credit_recheck"] is True
