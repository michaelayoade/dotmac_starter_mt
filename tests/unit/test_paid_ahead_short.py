"""D-755: a period paid ahead that costs more waits, and its money is its own."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import period_port
from dotmac_subscriptions import next_hold
from dotmac_subscriptions.statuses import NotCharged


def _key(fact: str) -> SimpleNamespace:
    return SimpleNamespace(
        source_system="subscriptions",
        source_kind="recurring_charge_occurrence",
        source_fact_id=fact,
        source_fact_version="2",
    )


def test_only_this_charges_own_money_is_found(monkeypatch) -> None:
    hold = SimpleNamespace(
        id=uuid4(), why="next_period", amount=Decimal(1075), **vars(_key("mine"))
    )
    other = SimpleNamespace(
        id=uuid4(), why="charge", amount=Decimal(5), **vars(_key("mine"))
    )
    monkeypatch.setattr(
        period_port,
        "open_holds",
        stand_in(period_port.open_holds, lambda *a: [other, hold]),
    )
    assert period_port.paid_ahead(None, None, uuid4(), _key("mine")) == (
        hold.id,
        Decimal(1075),
    )
    assert period_port.paid_ahead(None, None, uuid4(), _key("another")) is None


@pytest.mark.parametrize(
    ("answer", "said", "released"),
    [
        ("waiting", None, []),  # the charge waits, the money stays for it
        ("paid", None, ["used"]),
        ("needs_a_look", NotCharged.needs_a_look, []),
    ],
)
def test_a_dearer_period_waits_and_keeps_its_money(
    monkeypatch, answer, said, released
) -> None:
    ended: list[str] = []
    monkeypatch.setattr(
        next_hold, "lock_account", stand_in(next_hold.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(
        next_hold, "release", lambda ctx, row, state, why: ended.append(state)
    )
    monkeypatch.setattr(
        next_hold,
        "ask_for_charges",
        stand_in(
            next_hold.ask_for_charges, lambda *a: (SimpleNamespace(state=answer),)
        ),
    )
    db = SimpleNamespace(
        begin_nested=nullcontext,
        add=lambda row: None,
        flush=lambda: None,
        refresh=lambda *a, **k: None,
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    bought = SimpleNamespace(id=uuid4(), state="held", billing_account_id=uuid4())
    as_of = SimpleNamespace(isoformat=lambda: "day")

    why = next_hold.take_paid_ahead(ctx, bought, object(), object(), as_of)

    assert why == said
    assert ended == released
