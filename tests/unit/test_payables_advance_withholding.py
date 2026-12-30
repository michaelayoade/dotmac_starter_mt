"""D-632: an advance keeps back its own share; D-635: what was paid ahead for
a bill whose tax waits is left out of its payment. Written new, not run.
Stand-ins: the settings, tax's determination and the register calls."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import actions, bills, refunds
from dotmac_payables.contracts import InvalidAmount
from dotmac_payables.records import SupplierAdvance

_DAY = date(2026, 1, 5)


def _advance(**over):
    said = {
        "number": "ADV-1",
        "supplier": uuid4(),
        "paid": Decimal("400000"),
        "before_tax": None,
        "purchase_order": uuid4(),
        "paid_on": _DAY,
        "currency_code": "NGN",
        "withheld": None,
        "withheld_account": None,
        "refunded": None,
        "refunded_tax": None,
    }
    return SimpleNamespace(**(said | over))


def test_the_share_is_on_the_part_without_vat(monkeypatch) -> None:
    asked: dict = {}
    monkeypatch.setattr(
        actions.withholding,
        "for_advances",
        stand_in(actions.withholding.for_advances, lambda *a: uuid4()),
    )
    monkeypatch.setattr(
        actions.match,
        "order_totals",
        stand_in(
            actions.match.order_totals,
            lambda *a: (Decimal("1000000"), Decimal("1075000")),
        ),
    )

    def _for(db, **how):
        asked.update(how)
        return (SimpleNamespace(amount=Decimal("18604.65"), account_ref="wht"),)

    monkeypatch.setattr(actions.withholding, "withholdings_for", _for)
    monkeypatch.setattr(
        actions.withholding,
        "counts_when_paid",
        stand_in(actions.withholding.counts_when_paid, lambda *a, **k: None),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None),
        tenant_id=uuid4(),
        now=datetime(2026, 1, 5, tzinfo=UTC),
    )
    advance = _advance()

    actions._withhold_on_advance(ctx, advance)

    assert asked["base"] == Decimal("372093.02")
    assert advance.withheld == Decimal("18604.65")


def test_without_an_order_the_part_without_vat_is_asked(monkeypatch) -> None:
    monkeypatch.setattr(
        actions.withholding,
        "for_advances",
        stand_in(actions.withholding.for_advances, lambda *a: uuid4()),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(InvalidAmount, match="without VAT"):
        actions._withhold_on_advance(ctx, _advance(purchase_order=None))


def test_a_refund_takes_its_share_of_the_tax_with_no_penny_left() -> None:
    supplier = uuid4()
    advance = _advance(
        supplier=supplier,
        status="paid",
        used=None,
        withheld=Decimal("10.00"),
        paid=Decimal("300"),
    )
    locked = SimpleNamespace(one=lambda model: advance)
    shares = []
    for _ in range(3):
        refund = SimpleNamespace(
            credit=None,
            advance=uuid4(),
            refunded=Decimal("100"),
            refunded_on=_DAY,
            supplier=supplier,
            currency_code="NGN",
            withheld=None,
        )
        refunds.take(locked, refund, None, datetime(2026, 1, 5, tzinfo=UTC))
        shares.append(refund.withheld)
    assert shares == [Decimal("3.33"), Decimal("3.34"), Decimal("3.33")]
    assert advance.refunded == Decimal("300")


def test_a_bill_whose_tax_waits_keeps_the_advance_off(monkeypatch) -> None:
    advance = SupplierAdvance(paid=Decimal("400000"))
    invoice = SimpleNamespace(tenant_id=uuid4(), id=uuid4())
    monkeypatch.setattr(bills, "_advances_for", lambda db, i: [advance])
    monkeypatch.setattr(
        bills, "_tax_waits", stand_in(bills._tax_waits, lambda *a: True)
    )
    assert bills.advances_kept_off(None, invoice) == [advance]
    monkeypatch.setattr(
        bills, "_tax_waits", stand_in(bills._tax_waits, lambda *a: False)
    )
    assert bills.advances_kept_off(None, invoice) == []


def test_after_a_reversed_refund_the_last_one_takes_what_is_left() -> None:
    advance = _advance(paid=Decimal("300"), withheld=Decimal("10.00"))

    def back(amount: str, sign: int = 1, share: Decimal | None = None) -> Decimal:
        if share is None:
            share = refunds.tax_share(advance, Decimal(amount))
        advance.refunded = (advance.refunded or Decimal(0)) + sign * Decimal(amount)
        advance.refunded_tax = (advance.refunded_tax or Decimal(0)) + sign * share
        return share

    first = back("100")
    back("50")
    back("100", -1, first)  # the first is reversed
    rest = refunds.tax_share(advance, Decimal("250"))
    assert rest + advance.refunded_tax == Decimal("10.00")
