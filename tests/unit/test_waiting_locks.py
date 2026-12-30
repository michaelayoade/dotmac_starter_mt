"""Where a waiting row is locked, and what is locked before it (L1, D-1657)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.commands import Key
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, funded_charge, waiting, waiting_money
from dotmac_money_flows.contracts import RatedChargeKeyV1


def test_the_reading_in_paying_order_locks_no_waiting_row(monkeypatch) -> None:
    locked: list[bool] = []

    def row(db, tenant_id, key, *, lock=False):
        locked.append(lock)

    key = RatedChargeKeyV1("subscriptions", "recurring_charge_occurrence", "a", "1")
    rows = [
        SimpleNamespace(charge_ref=funded_charge.charge_ref_for(key), service_ref=None)
    ]
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: rows))
    ports = SimpleNamespace(charges=SimpleNamespace(read=lambda db, **k: None))
    monkeypatch.setattr(waiting, "_row", row)
    monkeypatch.setattr(
        funded_charge, "_ranks", stand_in(funded_charge._ranks, lambda *a: [])
    )
    monkeypatch.setattr(
        funded_charge,
        "_read_policy",
        stand_in(funded_charge._read_policy, lambda *a: None),
    )
    monkeypatch.setattr(charging, "charge_ports", lambda: ports)
    funded_charge.waiting_in_order(db, uuid4(), uuid4(), datetime.now(UTC))
    assert locked == [False]


def test_a_call_takes_its_account_once_before_any_waiting_row(monkeypatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        charging,
        "lock_account",
        stand_in(charging.lock_account, lambda *a: order.append("account")),
    )
    monkeypatch.setattr(charging, "_check", lambda charge: None)
    monkeypatch.setattr(
        waiting,
        "stopped",
        stand_in(waiting.stopped, lambda *a: order.append("waiting row") or True),
    )
    monkeypatch.setattr(
        waiting, "reason_of", stand_in(waiting.reason_of, lambda *a: "stopped")
    )
    account = uuid4()
    charges = [SimpleNamespace(key=n, billing_account_id=account) for n in "abc"]
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    charging.ask_for_charges(ctx, charges, Key("job", "once"))
    assert order == ["account"] + ["waiting row"] * 3


def test_a_reason_is_kept_under_the_account_lock(monkeypatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        charging,
        "lock_account",
        stand_in(charging.lock_account, lambda *a: order.append("account")),
    )
    monkeypatch.setattr(
        waiting, "reason_of", stand_in(waiting.reason_of, lambda *a: None)
    )
    monkeypatch.setattr(
        waiting, "keep", stand_in(waiting.keep, lambda *a: order.append("waiting row"))
    )
    error = charging.DocumentsRefused("total_differs", "changed")
    waiting_money.say_why(
        None, uuid4(), uuid4(), datetime.now(UTC), [("key", error)], []
    )
    assert order == ["account", "waiting row"]


def test_what_is_short_is_said_under_the_account_lock(monkeypatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        charging,
        "lock_account",
        stand_in(charging.lock_account, lambda *a: order.append("account")),
    )
    monkeypatch.setattr(
        waiting,
        "paid_short",
        stand_in(waiting.paid_short, lambda *a: order.append("waiting row")),
    )
    waiting_money.say_short(None, uuid4(), uuid4(), [("a", None), ("b", None)])
    assert order == ["account", "waiting row", "waiting row"]
    waiting_money.say_short(None, uuid4(), uuid4(), [])
    assert len(order) == 3
