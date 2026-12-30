"""After a payment that never came in.

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_back, money_buttons
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2026, 4, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    ("months", "bounced", "asked"),
    [(6, True, True), (0, True, False), (6, False, False)],
)
def test_a_typed_payment_needs_a_reason_after_a_bounce(
    monkeypatch, months, bounced, asked
) -> None:
    monkeypatch.setattr(money_back, "resolve", lambda db, spec, **kw: months)
    monkeypatch.setattr(
        money_back,
        "bounced_since",
        stand_in(money_back.bounced_since, lambda *a: bounced),
    )
    assert money_back.needs_reason_after_bounce(None, uuid4(), uuid4(), NOW) is asked


def test_a_reason_is_enough(monkeypatch) -> None:
    monkeypatch.setattr(
        money_back,
        "needs_reason_after_bounce",
        stand_in(money_back.needs_reason_after_bounce, lambda *a: True),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), now=NOW)
    with pytest.raises(ActionRefused):
        money_buttons._after_bounce(ctx, uuid4(), {})
    money_buttons._after_bounce(ctx, uuid4(), {"why": "cash at the counter"})


def test_one_key_for_one_bounce(monkeypatch) -> None:
    told: list = []
    monkeypatch.setattr(
        money_back,
        "customer_of_account",
        stand_in(money_back.customer_of_account, lambda db, **kw: uuid4()),
    )
    monkeypatch.setattr(money_back, "TELL_BOUNCE", [lambda *a: told.append(a[-2])])
    bounce = money_back.BounceV1(
        uuid4(), Money.of(Decimal("3000.00"), currency("NGN")), NOW, ("INV-1",), ()
    )
    for _ in range(2):
        money_back.tell_bounced(None, uuid4(), uuid4(), bounce)
    assert told == [str(bounce.settlement_id)] * 2
