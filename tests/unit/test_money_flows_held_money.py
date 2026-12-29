"""Money held for one charge is free for nothing else (D-599). Written, not run."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_money_flows.charging as charging
import dotmac_money_flows.funded_charge as flows
import pytest
from dotmac_billing import BillingConflict, BillingRuleViolation
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows.contracts import FundedChargeRefused


@pytest.mark.parametrize(("free", "fits"), [("10000", True), ("4000", False)])
def test_a_charge_fits_the_free_money_not_the_unused(monkeypatch, free, fits) -> None:
    # 10,000 unused on the account, 6,000 of it held for another charge
    amount = SimpleNamespace(amount=Decimal(10000))
    monkeypatch.setattr(
        flows,
        "get_funding_availability",
        stand_in(flows.get_funding_availability, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        flows, "money_for", stand_in(flows.money_for, lambda *a, **k: Decimal(free))
    )
    monkeypatch.setattr(
        flows, "_amount_at", stand_in(flows._amount_at, lambda *a: amount)
    )
    monkeypatch.setattr(flows, "_aside", stand_in(flows._aside, lambda *a: Decimal(0)))
    ctx = SimpleNamespace(
        db=None,
        scope=None,
        ports=SimpleNamespace(charges=SimpleNamespace(may_withhold=False)),
    )
    charge = SimpleNamespace(sale_line=None, key=None)
    assert flows._fits(ctx, charge, uuid4(), None) is fits


@pytest.mark.parametrize(
    "error",
    [
        BillingRuleViolation("money_held", "6,000 is held"),
        BillingConflict("other", "other evidence"),
        FundedChargeRefused("charge_command_mismatch"),
        ConflictError("Asked with other content.", code="effect_differs"),
    ],
)
def test_one_refused_charge_of_a_run_is_kept_and_the_next_is_asked(
    monkeypatch, error
) -> None:
    kept, asked = [], []
    first, second = (
        SimpleNamespace(key="a", billing_account_id=1),
        SimpleNamespace(key="b", billing_account_id=1),
    )

    def ask(db, scope, charge):
        asked.append(charge.key)
        if charge.key == "a":
            raise error
        return SimpleNamespace(invoice_id="i", state="charged")

    monkeypatch.setattr(charging, "_asked", ask)
    monkeypatch.setattr(charging, "conflict_savepoint", lambda db: nullcontext())
    monkeypatch.setattr(
        charging.waiting,
        "stopped",
        stand_in(charging.waiting.stopped, lambda *a: False),
    )
    monkeypatch.setattr(
        charging.waiting, "charged", stand_in(charging.waiting.charged, lambda *a: None)
    )
    monkeypatch.setattr(
        charging.waiting,
        "keep",
        lambda db, tenant, key, account, refused: kept.append(key) or refused.said,
    )
    scope = SimpleNamespace(tenant_id=uuid4())
    for charge in (first, second):
        charging._ask(None, scope, charge, keep_refused=True)

    assert asked == ["a", "b"] and kept == ["a"]


def test_a_busy_record_still_stops_the_run(monkeypatch) -> None:
    def ask(db, scope, charge):
        raise ConflictError("Busy.", code="busy")

    monkeypatch.setattr(charging, "_asked", ask)
    monkeypatch.setattr(charging, "conflict_savepoint", lambda db: nullcontext())
    with pytest.raises(ConflictError):
        charging._asked_alone(None, None, None)


@pytest.mark.parametrize(("ahead", "takes"), [("1075", "25"), ("1200", "0")])
def test_a_waiting_charge_takes_what_is_not_paid_ahead_for_it(
    monkeypatch, ahead, takes
) -> None:
    # D-938: 1,100 wait and 1,075 are held for it: a warning counts 25, not 1,100
    monkeypatch.setattr(flows, "charge_ref_for", lambda key: "k")
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows, "_aside", stand_in(flows._aside, lambda *a: Decimal(ahead))
    )
    monkeypatch.setattr(
        flows,
        "_amount_at",
        stand_in(flows._amount_at, lambda *a: SimpleNamespace(amount=Decimal(1100))),
    )
    monkeypatch.setattr(
        charging,
        "charge_ports",
        lambda: SimpleNamespace(
            charges=SimpleNamespace(read=lambda db, **k: SimpleNamespace(due_at=None))
        ),
    )
    row = SimpleNamespace(billing_account_id=uuid4())
    db = SimpleNamespace(scalar=lambda query: row)
    assert flows.waiting_amount(db, uuid4(), None) == Decimal(takes)
