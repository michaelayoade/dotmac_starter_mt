"""A credit beyond the money gives back what goodwill paid, as goodwill
(D-783). Not run yet."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_billing.money_back as money_back
import pytest
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2027, 3, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("wanted", "given"), [("0", []), ("25", ["25"]), ("50", ["30", "20"])]
)
def test_newest_use_first_and_no_more_than_wanted(monkeypatch, wanted, given) -> None:
    rows = [
        (SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2), Decimal("30")),
        (SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2), Decimal("40")),
    ]
    said = []
    monkeypatch.setattr(
        money_back,
        "_free_goodwill",
        stand_in(money_back._free_goodwill, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        money_back, "_goodwill_on", stand_in(money_back._goodwill_on, lambda *a: rows)
    )
    monkeypatch.setattr(
        money_back,
        "reverse_non_cash_credit_application",
        lambda db, *, scope, command, _closed_by_caller: said.append(
            (command.amount.amount, _closed_by_caller)
        ),
    )
    total = money_back._goodwill_back(
        None,
        None,
        SimpleNamespace(id=uuid4()),
        Decimal(wanted),
        occurred_at=NOW,
        source_ref="made up",
        actor_ref="someone",
    )
    assert said == [(Decimal(amount), True) for amount in given]
    assert total == sum((Decimal(amount) for amount in given), Decimal(0))


@pytest.mark.parametrize(("restricted", "moves"), [(True, 2), (False, 0)])
def test_goodwill_for_one_invoice_is_freed(monkeypatch, restricted, moves) -> None:
    """D-822: it comes back as goodwill the customer can use."""
    invoice = SimpleNamespace(id=uuid4())
    old = SimpleNamespace(
        grant_id=uuid4(),
        billing_account_id=uuid4(),
        classification=object(),
        restricted_document_id=invoice.id if restricted else None,
    )
    said = []
    monkeypatch.setattr(
        money_back,
        "get_non_cash_credit_grant",
        stand_in(money_back.get_non_cash_credit_grant, lambda *a, **k: old),
    )
    for name in ("reduce_non_cash_credit_grant", "grant_non_cash_credit"):
        monkeypatch.setattr(
            money_back, name, lambda db, *, scope, command: said.append(command)
        )
    money_back._free_goodwill(
        None,
        None,
        invoice,
        SimpleNamespace(grant_id=old.grant_id, currency="NGN", minor_units=2),
        Decimal("40"),
        occurred_at=NOW,
        ref="made up",
        actor_ref="someone",
    )
    assert len(said) == moves
    if moves:
        assert [c.amount.amount for c in said] == [Decimal("40"), Decimal("40")]
        assert said[1].restricted_document_id is None
