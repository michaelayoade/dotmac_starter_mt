"""A part of a purchase's tax taken back."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_tax import charged

NGN = currency("NGN")
DAY = date(2026, 12, 27)
CODE = uuid.uuid4()


def _money(amount: str) -> Money:
    return Money.of(Decimal(amount), NGN)


@pytest.fixture
def booked(monkeypatch: pytest.MonkeyPatch):
    """1,000 base, 100 tax, half deductible: the register holds 50."""
    left = [Decimal(1000), Decimal(50)]
    first = SimpleNamespace(
        transaction_side="input",
        currency_code="NGN",
        occurred_on=DAY,
        source_version="1",
        components=[SimpleNamespace(tax_code_id=CODE, rule_id=uuid.uuid4())],
    )
    monkeypatch.setattr(
        charged, "_first_locked", stand_in(charged._first_locked, lambda *_: first)
    )
    monkeypatch.setattr(charged, "_found", stand_in(charged._found, lambda *_: None))
    monkeypatch.setattr(
        charged,
        "_left",
        stand_in(charged._left, lambda *_: {CODE: (left[0], left[1], left[1])}),
    )

    def mirror(db, entry, *, amounts, **_: object) -> None:
        base, tax, _part = amounts[CODE]
        left[0] -= base
        left[1] -= tax

    monkeypatch.setattr(charged, "_mirror", mirror)
    rule = SimpleNamespace(recoverable_rate=Decimal("0.5"))
    return SimpleNamespace(get=lambda *_: rule), left


def _take(db, once: str, base: str, tax: str) -> Decimal:
    return charged.take_back_charged_part(
        db,
        tenant_id=uuid.uuid4(),
        source_ref="payables.supplier_bill_line:x",
        once_ref=once,
        day=DAY,
        base=_money(base),
        tax=_money(tax),
        now=datetime(2026, 12, 27, tzinfo=UTC),
    ).amount


def test_three_parts_come_to_exactly_nothing(booked) -> None:
    db, left = booked

    taken = [
        _take(db, "a", "333.33", "33.33"),
        _take(db, "b", "333.33", "33.33"),
        _take(db, "c", "333.34", "33.34"),
    ]

    assert sum(taken) == 50 and left == [0, 0]


def test_more_than_is_left_is_refused(booked) -> None:
    db, _ = booked

    with pytest.raises(charged.service.TaxRuleViolation, match="more than is left"):
        _take(db, "a", "1000.01", "100.00")


def test_nothing_registered_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        charged, "_first_locked", stand_in(charged._first_locked, lambda *_: None)
    )

    assert _take(None, "a", "10.00", "1.00") == 0


def test_the_whole_base_with_less_tax_takes_only_what_it_says(booked) -> None:
    db, left = booked

    assert _take(db, "a", "1000.00", "60.00") == 30
    assert left == [0, 20]
