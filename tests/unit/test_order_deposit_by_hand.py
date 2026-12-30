"""D-574: a deposit staff record on an order is taken; no job can say the same."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import orders


@pytest.mark.parametrize(
    ("evidence", "person", "taken"),
    [
        ("MANUAL", object(), True),
        ("MANUAL", None, False),
        ("recorded_by_hand", object(), False),
        ("PROVIDER_CALLBACK", None, True),
    ],
)
def test_what_the_deposit_road_accepts(monkeypatch, evidence, person, taken):
    said = {}

    def run(db, scope, name, value, *, key, at, ports):
        said[name] = ports.confirmation_evidence
        return uuid4()

    provider = frozenset({"PROVIDER_CALLBACK", "PROVIDER_RECONCILIATION"})
    policy = SimpleNamespace(accepted_confirmation_sources=provider)
    monkeypatch.setattr(orders, "run_billing", run)
    monkeypatch.setattr(
        orders, "hold_for_order", stand_in(orders.hold_for_order, lambda *a, **k: None)
    )
    monkeypatch.setattr(orders, "signed_in_person", lambda db: person)
    monkeypatch.setattr(
        orders,
        "settle_ports",
        lambda: SimpleNamespace(policy=SimpleNamespace(read=lambda db, scope: policy)),
    )
    ctx = SimpleNamespace(db=object(), tenant_id=uuid4(), now=datetime.now(UTC))
    received = SimpleNamespace(
        confirmation_evidence=evidence, billing_account_id=uuid4(), amount=None
    )

    orders.take_order_deposit(ctx, uuid4(), received, "key")

    assert (evidence in said["billing.payment.receive"]) is taken
