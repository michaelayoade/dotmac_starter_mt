"""The typed invoice before it is issued: what a line comes to. Made-up data,
figures worked out by hand. Written, not run (no tests until phase 13)."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import invoice_draft
from dotmac_billing.documents import DocumentsRefused
from dotmac_billing.invoice_draft import (
    DISCOUNT_TOO_MUCH,
    NEGATIVE,
    NOT_EXACT,
    NOT_POSITIVE,
    priced,
    taxed,
)
from dotmac_kernel.lists import ActionRefused

D = Decimal


@pytest.mark.parametrize(
    ("count", "price", "discount", "amount"),
    [
        ("3", "1000.00", None, "3000.00"),
        ("3", "1000.00", "100.00", "2900.00"),
        ("2.5", "400.00", None, "1000.00"),
        ("1", "250.00", "250.00", "0.00"),
    ],
)
def test_a_line_is_quantity_times_price_less_discount(count, price, discount, amount):
    found = priced(D(count), D(price), None if discount is None else D(discount), 2)
    assert found.amount == D(amount)
    assert found.discount == D(discount or "0")


@pytest.mark.parametrize(
    ("count", "price", "discount", "said"),
    [
        ("0", "10.00", None, NOT_POSITIVE),
        ("1", "-0.01", None, NEGATIVE),
        ("0.5", "10.01", None, NOT_EXACT),  # 5.005
        ("7", "0.333333", None, NOT_EXACT),  # 2.333331
        ("1", "10.00", "10.01", DISCOUNT_TOO_MUCH),
        ("1", "10.00", "0.005", DISCOUNT_TOO_MUCH),
    ],
)
def test_a_line_that_would_round_or_go_below_zero_is_refused(
    count, price, discount, said
):
    with pytest.raises(ActionRefused) as refused:
        priced(D(count), D(price), None if discount is None else D(discount), 2)
    assert refused.value.word == said


def _line(category: str) -> SimpleNamespace:
    return SimpleNamespace(
        quantity=D("2"),
        price=D("150.00"),
        discount=None,
        tax_category=category,
        price_includes_tax=False,
    )


def test_with_vat_off_every_line_is_worked_out_without_vat(monkeypatch):
    # the company has answered that it charges no VAT
    monkeypatch.setattr(invoice_draft, "untaxed", lambda db, tenant_id: None)
    account = SimpleNamespace(id=None, currency="XTS", minor_units=2)
    for category in ("exempt", "standard"):
        net, vat, total = taxed(None, None, account, _line(category), None)
        figures = (net.amount, vat.amount, total.amount)
        assert figures == (D("300.00"), D("0"), D("300.00"))


def test_vat_not_answered_refuses_an_exempt_line_too(monkeypatch):
    def unanswered(db, tenant_id):
        raise DocumentsRefused("tax_not_set_up", "not answered")

    monkeypatch.setattr(invoice_draft, "untaxed", unanswered)
    account = SimpleNamespace(id=None, currency="XTS", minor_units=2)
    with pytest.raises(ActionRefused):
        taxed(None, None, account, _line("exempt"), None)
