"""Who is asked about tax a customer keeps back, and under what."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import by_hand as billing_by_hand  # noqa: F401
from dotmac_billing import tax_link
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in

DAY = date(2026, 7, 10)
AT = datetime(2026, 7, 10, tzinfo=UTC)


def _never(*args, **kwargs):
    raise AssertionError("a prepaid invoice asks nothing about withholding")


def test_a_prepaid_typed_invoice_is_not_asked(monkeypatch) -> None:
    amount = Money.of("100000", currency("NGN"))
    result = SimpleNamespace(net_amount=amount, tax_amount=amount, gross_amount=amount)
    fact = SimpleNamespace(source_version="1")
    monkeypatch.setattr(
        tax_link,
        "_tax_fact",
        stand_in(tax_link._tax_fact, lambda *a, **k: (fact, (), None)),
    )
    monkeypatch.setattr(
        tax_link, "_preview", stand_in(tax_link._preview, lambda *a, **k: None)
    )
    monkeypatch.setattr(
        tax_link, "_expected_withheld", stand_in(tax_link._expected_withheld, _never)
    )
    monkeypatch.setattr(tax_link, "_evidence", lambda result: None)
    monkeypatch.setattr(
        tax_link, "_customer", stand_in(tax_link._customer, lambda *a: uuid4())
    )
    monkeypatch.setattr(
        tax_link,
        "determine_tax_set_v2",
        stand_in(tax_link.determine_tax_set_v2, lambda *a, **k: result),
    )
    monkeypatch.setattr(tax_link, "TaxFactV2", lambda *a, **k: None)
    monkeypatch.setattr(tax_link, "InvoiceTaxEvidenceV2", lambda *a, **k: None)
    tax_link._LineTax().determine(
        None,
        uuid4(),
        billing_account_id=uuid4(),
        category="service",
        amount=amount,
        price_includes_tax=False,
        day=DAY,
        source_ref="billing.by_hand:1",
        at=AT,
        expect_withheld=False,
    )


@pytest.mark.parametrize("customer", [None, "customer"])
def test_tax_is_asked_under_the_customer_or_the_account(monkeypatch, customer) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        tax_link,
        "withheld_codes",
        stand_in(
            tax_link.withheld_codes,
            lambda db, **said: asked.append(said["customer_ref"]) or (),
        ),
    )
    account = uuid4()
    sale = SimpleNamespace(
        counterparty_ref=customer,
        jurisdiction_id=uuid4(),
        fact_kind="invoice",
        recognition_basis_code="accrual",
        occurred_on=DAY,
    )
    found = tax_link._expected_withheld(
        None, uuid4(), sale, account, Money.of("1", currency("NGN")), AT
    )
    assert found == ((), ())
    assert asked == [customer or str(account)]
