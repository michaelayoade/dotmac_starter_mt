"""Money recorded for a named invoice takes no more than the invoice asks.
No database: stand-ins. Not run yet."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import named_invoice
from dotmac_kernel.money import Money, currency

NGN = currency("NGN")
AT = datetime(2026, 6, 1, tzinfo=UTC)


def _money(value: str) -> Money:
    return Money.of(Decimal(value), NGN)


def _invoice_says(monkeypatch, *, owed, expected="0.00"):
    for name, value in (
        ("_document_outstanding", Decimal(owed)),
        ("_awaiting_credit", Decimal(0)),
        ("_undischarged_frozen_withholding", Decimal(expected)),
    ):
        monkeypatch.setattr(
            named_invoice.service, name, lambda *a, value=value, **k: value
        )


def _db():
    found = SimpleNamespace(id=uuid4(), issued_at=AT)
    row = SimpleNamespace(currency=_money("0.00").currency.code)
    return SimpleNamespace(
        execute=lambda q: SimpleNamespace(first=lambda: found),
        get=lambda *a: row,
    )


@pytest.mark.parametrize(
    ("paid", "owed", "put"),
    [("100.00", "60.00", "60.00"), ("40.00", "60.00", "40.00")],
)
def test_it_takes_what_the_invoice_still_asks(monkeypatch, paid, owed, put) -> None:
    ran = []
    _invoice_says(monkeypatch, owed=owed)
    monkeypatch.setattr(
        named_invoice, "run_command", lambda ctx, command, value, key: ran.append(value)
    )
    db = _db()
    said = named_invoice.put_on_invoice(
        SimpleNamespace(db=db, tenant_id=uuid4()),
        object(),
        account_id=uuid4(),
        number="INV-1",
        amount=_money(paid),
        paid_at=AT,
        source_ref="made up",
    )
    assert said == _money(put)
    assert [value.amount for value in ran] == [_money(put)]


@pytest.mark.parametrize(
    ("paid", "put", "whole"),
    [
        ("107500.00", "107500.00", True),  # D-760: paid in full, nothing withheld
        ("110000.00", "107500.00", True),
        ("102500.00", "102500.00", False),  # the tax stays expected
        ("104000.00", "102500.00", False),
    ],
)
def test_tax_expected_to_be_kept_back(monkeypatch, paid, put, whole) -> None:
    ran = []
    _invoice_says(monkeypatch, owed="107500.00", expected="5000.00")
    monkeypatch.setattr(
        named_invoice, "run_command", lambda ctx, command, value, key: ran.append(value)
    )
    named_invoice.put_on_invoice(
        SimpleNamespace(db=_db(), tenant_id=uuid4()),
        object(),
        account_id=uuid4(),
        number="INV-1",
        amount=_money(paid),
        paid_at=AT,
        source_ref="made up",
    )
    assert [(v.amount, v.named_payment) for v in ran] == [(_money(put), whole)]


def test_a_number_that_fits_nothing_puts_nothing(monkeypatch) -> None:
    db = SimpleNamespace(execute=lambda q: SimpleNamespace(first=lambda: None))
    assert (
        named_invoice.put_on_invoice(
            SimpleNamespace(db=db, tenant_id=uuid4()),
            object(),
            account_id=uuid4(),
            number="nothing",
            amount=_money("1.00"),
            paid_at=AT,
            source_ref="made up",
        )
        is None
    )
