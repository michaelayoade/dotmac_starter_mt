"""Payments loaded from a file are money, one per reference."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import papers, payment_import
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_imports import ImportRecord
from dotmac_kernel.exceptions import BadRequestError


def test_the_import_is_money_under_the_receiving_right() -> None:
    assert PAYMENT_KIND.money and PAYMENT_KIND.permission == "billing.payment.receive"
    assert PAYMENT_KIND.record_key == ("reference",)
    assert "imports" not in papers.module_with_papers.dependencies  # a link


def test_a_row_may_say_that_another_than_the_customer_paid() -> None:
    names = {f.name for f in PAYMENT_KIND.fields.fields}
    assert {"paid_by", "paid_by_name"} <= names


def test_a_file_holds_its_accounts_then_its_banks(monkeypatch) -> None:
    """D-1083: one order whatever order the rows are in."""
    monkeypatch.setattr(
        payment_import,
        "_accounts",
        lambda context, record: [SimpleNamespace(id=record.first["account"])],
    )
    rows = [
        SimpleNamespace(first={"account": "b", "paid_into": "ZEN"}),
        SimpleNamespace(first={"account": "a", "paid_into": "GTB"}),
        SimpleNamespace(first={"account": "a", "paid_into": "not known"}),
    ]
    names = PAYMENT_KIND.locks(None, rows)
    assert sorted(names) == ["1:a", "1:b", "2:GTB", "2:ZEN"]
    assert PAYMENT_KIND.acquire is not None


def _says(amount: str) -> ImportRecord:
    return ImportRecord(rows=({"amount": amount},), row_numbers=(1,))


@pytest.mark.parametrize(
    ("said", "code", "amount"),
    [
        ("40000", "NGN", "40000.00"),
        ("40000.01", "NGN", "40000.01"),
        ("40000.010", "NGN", "40000.01"),  # a nought at the end says nothing more
        ("12.345", "KWD", "12.345"),
    ],
)
def test_an_amount_is_taken_as_it_is(said: str, code: str, amount: str) -> None:
    taken = payment_import._amount(_says(said), code)
    assert (taken.amount, taken.currency.code) == (Decimal(amount), code)


@pytest.mark.parametrize(("said", "code"), [("40000.009", "NGN"), ("100.5", "JPY")])
def test_an_amount_is_never_rounded(said: str, code: str) -> None:
    """D-2480."""
    with pytest.raises(BadRequestError, match=f"not an exact {code} amount"):
        payment_import._amount(_says(said), code)
