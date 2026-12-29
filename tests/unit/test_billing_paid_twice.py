"""The same money from another source is questioned before it is booked."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import paid_twice
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in


def _command(reason: str) -> SimpleNamespace:
    return SimpleNamespace(
        another_payment=reason,
        billing_account_id=uuid4(),
        amount=Money.of(Decimal(5), Currency("NGN", 2)),
        occurred_at=datetime.now(UTC),
        source_system="sales",
        source_settlement_key="k",
        confirmation_evidence="MANUAL",
    )


def _db() -> SimpleNamespace:
    return SimpleNamespace(execute=lambda *a: None, scalar=lambda *a: None)


def test_a_twin_from_another_source_is_refused_and_named(monkeypatch) -> None:
    found = ("pay-1", datetime.now(UTC))
    monkeypatch.setattr(
        paid_twice, "_other", stand_in(paid_twice._other, lambda db, **kw: found)
    )
    with pytest.raises(BillingRuleViolation) as refused:
        paid_twice.refuse_paid_twice(_db(), tenant_id=uuid4(), command=_command(""))
    assert refused.value.code == "billing.paid_twice"
    assert refused.value.details["other"] == "pay-1"


def test_a_reason_says_it_is_another_payment(monkeypatch) -> None:
    monkeypatch.setattr(
        paid_twice,
        "_other",
        stand_in(paid_twice._other, lambda db, **kw: pytest.fail("asked")),
    )
    paid_twice.refuse_paid_twice(
        _db(), tenant_id=uuid4(), command=_command("second month")
    )


@pytest.mark.parametrize("evidence", ["provider_settled", "uploaded_proof"])
def test_confirmed_money_is_never_held_back(monkeypatch, evidence) -> None:
    monkeypatch.setattr(
        paid_twice,
        "_other",
        stand_in(paid_twice._other, lambda db, **kw: pytest.fail("asked")),
    )
    command = _command("")
    command.confirmation_evidence = evidence
    paid_twice.refuse_paid_twice(_db(), tenant_id=uuid4(), command=command)


def test_the_days_are_a_setting_starting_at_seven() -> None:
    assert paid_twice.PAID_TWICE_DAYS.default == 7
