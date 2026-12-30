"""A paid charge without an invoice keeps its goodwill (D-784), and goodwill
dates a waiting charge (D-782). Not run yet."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_money_flows.funded_charge as flows
import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2027, 3, 1, tzinfo=UTC)
NGN = currency("NGN")


@pytest.mark.parametrize(
    ("own", "goodwill", "money_held", "goodwill_held"),
    [
        ("100", "0", "100", None),
        ("60", "40", "60", "40"),  # part and part
        ("0", "100", None, "100"),  # goodwill covers all
        ("500", "40", "60", "40"),  # goodwill first, as the invoice takes it
        ("50", "40", None, None),  # short: nothing is kept
    ],
)
def test_what_is_kept_for_a_paid_charge(
    monkeypatch, own, goodwill, money_held, goodwill_held
) -> None:
    said = {}

    def billing(ctx, command, value, key, at):
        said[command] = value.amount.amount
        return uuid4()

    due = Money(Decimal("100"), NGN)
    monkeypatch.setattr(flows, "_amount_at", stand_in(flows._amount_at, lambda *a: due))
    monkeypatch.setattr(
        flows, "free_money", stand_in(flows.free_money, lambda *a, **k: Decimal(own))
    )
    monkeypatch.setattr(
        flows,
        "goodwill_left",
        stand_in(flows.goodwill_left, lambda *a: Decimal(goodwill)),
    )
    monkeypatch.setattr(
        flows, "_begin_service", stand_in(flows._begin_service, lambda *a: False)
    )
    monkeypatch.setattr(flows, "_signal", stand_in(flows._signal, lambda *a, **k: None))
    monkeypatch.setattr(flows, "_funded_billing", billing)
    monkeypatch.setattr(
        flows,
        "key_for_charge_ref",
        lambda ref: SimpleNamespace(
            source_system="s",
            source_kind="k",
            source_fact_id="f",
            source_fact_version="1",
        ),
    )
    monkeypatch.setattr("dotmac_money_flows.waiting_money.not_waiting", lambda *a: None)
    row = SimpleNamespace(
        id=uuid4(),
        billing_account_id=uuid4(),
        charge_ref="made up",
        service_ref=None,
        version=0,
        paid_from=None,
        hold_id=None,
        goodwill_hold_id=None,
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None),
        scope=None,
        tenant_id=uuid4(),
        ports=SimpleNamespace(charges=SimpleNamespace(may_withhold=False)),
    )
    flows._keep_paid(ctx, row, SimpleNamespace(), NOW)
    assert said.get("billing.funding.hold") == (
        None if money_held is None else Decimal(money_held)
    )
    assert said.get("billing.goodwill.set_aside") == (
        None if goodwill_held is None else Decimal(goodwill_held)
    )
    assert (row.paid_from is not None) == bool(said)


@pytest.mark.parametrize(
    ("gifts", "dated"),
    [
        ((), 0),
        ((("40", 20),), 20),  # goodwill came on the 20th: not before
        ((("40", -5),), 0),  # already there: the money's day
        ((("100", 3), ("10", 20)), 3),  # the second isn't needed
    ],
)
def test_goodwill_dates_a_waiting_charge(monkeypatch, gifts, dated) -> None:
    monkeypatch.setattr(
        flows,
        "_amount_at",
        stand_in(flows._amount_at, lambda *a: Money(Decimal("100"), NGN)),
    )
    monkeypatch.setattr(
        flows,
        "loose_goodwill",
        stand_in(
            flows.loose_goodwill,
            lambda *a, **k: [
                SimpleNamespace(
                    available=Decimal(amount), occurred_at=NOW + timedelta(days=days)
                )
                for amount, days in gifts
            ],
        ),
    )
    ctx = SimpleNamespace(db=None, scope=None)
    found = flows._dated_with_goodwill(ctx, None, uuid4(), NOW)
    assert found == NOW + timedelta(days=dated)
