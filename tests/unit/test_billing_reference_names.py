"""Whose payment has a reference: never kept in a refusal, and on the screen
only for who may read accounts. Made-up names. Written, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import account_holder, money_buttons, paid_twice, payment_import
from dotmac_billing.errors import BillingRuleViolation
from dotmac_imports import RowRejected
from dotmac_kernel.testing.stand_ins import stand_in

_WHO = "Ada Obi CUS-0001 (NGN)"
_DAY = date(2026, 1, 5)


def _named(monkeypatch, rights: set[str]) -> None:
    monkeypatch.setattr(
        account_holder,
        "account_in_words",
        stand_in(account_holder.account_in_words, lambda *a: _WHO),
    )
    monkeypatch.setattr(
        paid_twice,
        "held_codes",
        stand_in(paid_twice.held_codes, lambda *a: rights),
    )
    monkeypatch.setattr(
        paid_twice,
        "company_day",
        stand_in(paid_twice.company_day, lambda *a: _DAY),
    )


def test_the_rows_refusal_holds_neither_name_nor_number(monkeypatch) -> None:
    # also for somebody who may read accounts: the words are kept
    _named(monkeypatch, {"billing.account.read"})
    first = SimpleNamespace(
        amount=Decimal("40000"),
        minor_units=2,
        currency="NGN",
        occurred_at=datetime.now(UTC),
        billing_account_id=uuid4(),
    )
    party = SimpleNamespace(id=uuid4())
    context = SimpleNamespace(
        db=SimpleNamespace(
            get=lambda model, ident: party if model is payment_import.Party else first
        ),
        tenant_id=uuid4(),
        actor_id=party.id,
        run_id=uuid4(),
    )

    def refuse(*args: object) -> None:
        raise BillingRuleViolation("reference_in", "In already.", other=str(uuid4()))

    monkeypatch.setattr(
        payment_import,
        "_accounts",
        stand_in(payment_import._accounts, lambda *a: [(uuid4(), "NGN")]),
    )
    monkeypatch.setattr(
        payment_import, "_bank", stand_in(payment_import._bank, lambda *a: "")
    )
    monkeypatch.setattr(
        payment_import,
        "run_command",
        stand_in(payment_import.run_command, refuse),
    )
    row = SimpleNamespace(
        first={"date": "2026-01-05", "amount": "45000", "reference": "BANK-1"}
    )
    with pytest.raises(RowRejected) as refused:
        payment_import._write(context, row)
    assert str(refused.value) == (
        "A payment with this reference is already in: 40,000.00 NGN, "
        "05 January 2026. If this is another payment, say why."
    )


@pytest.mark.parametrize(
    ("rights", "whose"),
    [
        ({"billing.account.read"}, _WHO),
        ({"billing.payment.receive"}, "an account you may not see"),
    ],
)
def test_the_answer_before_saving_asks_the_right(monkeypatch, rights, whose) -> None:
    _named(monkeypatch, rights)
    monkeypatch.setattr(
        money_buttons,
        "company_day",
        stand_in(money_buttons.company_day, lambda *a: _DAY),
    )
    found = SimpleNamespace(
        amount=Decimal("40000"),
        currency="NGN",
        minor_units=2,
        occurred_at=datetime.now(UTC),
        account_id=uuid4(),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(execute=lambda q: SimpleNamespace(first=lambda: found)),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
    )
    said = money_buttons._used_by(ctx, "BANK-1")
    assert said == f"40,000.00 NGN, 2026-01-05, {whose}"
