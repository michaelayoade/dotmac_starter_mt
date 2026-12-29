"""One invoice for several charges: a credit that names a line is that line's."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_back, service
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in

NGN = Currency("NGN", 2)


def _invoice() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        currency="NGN",
        minor_units=2,
        grand_total=Decimal("300.00"),
        tax_total=Decimal("14.00"),
    )


def test_the_tax_of_a_line_credit_is_the_lines_own(monkeypatch) -> None:
    line = SimpleNamespace(
        id=uuid4(), total_amount=Decimal("100.00"), tax_amount=Decimal("0.00")
    )
    monkeypatch.setattr(
        money_back,
        "_credited",
        stand_in(money_back._credited, lambda *a: (Decimal(0), Decimal(0))),
    )
    monkeypatch.setattr(
        money_back, "credited_lines", stand_in(money_back.credited_lines, lambda *a: {})
    )
    found = money_back.credit_amounts(
        None,
        scope=None,
        invoice=_invoice(),
        total=Money.of(Decimal("50.00"), NGN),
        line=line,
    )
    assert found.tax.amount == 0
    assert found.pre_tax.amount == Decimal("50.00")


def test_a_line_is_not_credited_past_what_it_asked(monkeypatch) -> None:
    line = SimpleNamespace(
        id=uuid4(), total_amount=Decimal("100.00"), tax_amount=Decimal("7.00")
    )
    monkeypatch.setattr(
        money_back,
        "_credited",
        stand_in(money_back._credited, lambda *a: (Decimal(60), Decimal(4))),
    )
    monkeypatch.setattr(
        money_back,
        "credited_lines",
        stand_in(
            money_back.credited_lines, lambda *a: {line.id: (Decimal(60), Decimal(4))}
        ),
    )
    with pytest.raises(BillingRuleViolation) as refused:
        money_back.credit_amounts(
            None,
            scope=None,
            invoice=_invoice(),
            total=Money.of(Decimal("50.00"), NGN),
            line=line,
        )
    assert refused.value.code == "billing.credit_exceeds_line"


def test_an_empty_new_field_keeps_old_fingerprints() -> None:
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Old:
        reason: str

    @dataclass(frozen=True)
    class New:
        reason: str
        credits_line_id: object = None

    assert service._said(New("r")) == service._said(Old("r"))
