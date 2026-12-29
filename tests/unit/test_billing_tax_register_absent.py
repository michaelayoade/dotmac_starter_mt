"""A void or credit note of an invoice whose tax stands in the register.

Made-up data. Written, not run. A sale of 100.00 with 7.50 tax and no register
answering: refused, nothing taken. No tax on the invoice: nothing is asked.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_billing import BillingRuleViolation, tax_back
from dotmac_kernel.testing.stand_ins import stand_in

_AT = datetime(2026, 8, 1, tzinfo=UTC)
_INVOICE = SimpleNamespace(timezone="UTC")


def _void() -> None:
    tax_back.invoice_voided(None, scope=None, invoice=_INVOICE, at=_AT)


def test_refused_where_tax_stands_and_nothing_keeps_the_register(monkeypatch):
    sale = SimpleNamespace(determination=1)
    monkeypatch.setattr(
        tax_back, "_sales", stand_in(tax_back._sales, lambda *a: [sale])
    )
    monkeypatch.setattr(tax_back, "_registers", lambda: ())
    with pytest.raises(BillingRuleViolation) as said:
        _void()
    assert said.value.code == "billing.tax_register_absent"


def test_an_invoice_without_tax_asks_nobody(monkeypatch):
    monkeypatch.setattr(tax_back, "_sales", stand_in(tax_back._sales, lambda *a: []))
    monkeypatch.setattr(tax_back, "_registers", lambda: pytest.fail("asked"))
    _void()
