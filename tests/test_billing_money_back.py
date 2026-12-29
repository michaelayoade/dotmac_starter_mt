"""The split of a credit: VAT on the total returned so far, ending exactly on the
VAT of the invoice. Made-up figures (FIELDS-4, section 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_back
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in

NGN = Currency("NGN", 2)
_INVOICE = SimpleNamespace(
    id=uuid4(),
    grand_total=Decimal("10750.00"),
    tax_total=Decimal("750.00"),
    currency="NGN",
    minor_units=2,
)


@pytest.mark.parametrize(
    ("credited", "returned", "asked", "tax"),
    [
        ("0", "0", "3583.33", "250.00"),
        ("3583.33", "250.00", "7166.67", "500.00"),
    ],
)
def test_vat_follows_the_total_returned(
    monkeypatch, credited, returned, asked, tax
) -> None:
    monkeypatch.setattr(
        money_back,
        "_credited",
        stand_in(
            money_back._credited, lambda *_: (Decimal(credited), Decimal(returned))
        ),
    )
    # one line at one rate: the invoice's own proportion says the VAT
    monkeypatch.setattr(
        money_back, "_carried", stand_in(money_back._carried, lambda *_: None)
    )
    found = money_back.credit_amounts(
        None, scope=None, invoice=_INVOICE, total=Money.of(asked, NGN)
    )
    assert found.tax == Money.of(tax, NGN)
    assert found.pre_tax.amount + found.tax.amount == found.total.amount


def test_never_more_than_the_invoice_still_carries(monkeypatch) -> None:
    monkeypatch.setattr(
        money_back,
        "_credited",
        stand_in(
            money_back._credited, lambda *_: (Decimal("10000"), Decimal("697.67"))
        ),
    )
    with pytest.raises(BillingRuleViolation, match="more than"):
        money_back.credit_amounts(
            None, scope=None, invoice=_INVOICE, total=Money.of("751", NGN)
        )


@pytest.mark.parametrize(
    ("still_paid", "used_day", "unpaid"),
    [
        ("0.00", 20, "7166.67"),
        ("7166.67", 10, "0.00"),
    ],
)
def test_time_paid_for_follows_what_is_still_paid(still_paid, used_day, unpaid) -> None:
    start = datetime(2026, 6, 1, 9, tzinfo=UTC)
    until, owed = money_back.paid_time(
        total=Decimal("10750.00"),
        still_paid=Decimal(still_paid),
        starts_at=start,
        ends_at=start + timedelta(days=30),
        at=start + timedelta(days=used_day),
        zone="Africa/Lagos",
        minor_units=2,
    )
    assert owed == Decimal(unpaid)
    assert (until - start).days == int(Decimal(30) * Decimal(still_paid) / 10750)


def test_an_unused_order_deposit_is_owed_back_without_a_credit_note(
    monkeypatch,
) -> None:
    """The order's money is asked for, not sent: it goes to the requests to pay
    back, for that order only."""
    from dotmac_money_flows import orders

    seen: dict[str, object] = {}

    def ask(ctx, settlement_id, amount, reason, key, **kw):
        seen.update(amount=amount, key=key, **kw)
        return uuid4()

    monkeypatch.setattr(orders, "ask_for_order", ask)
    monkeypatch.setattr(orders, "company_zone", lambda db, tenant: UTC)
    order = uuid4()
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), now=datetime.now(UTC))
    orders.give_back_order_money(
        ctx, order, uuid4(), Money.of(Decimal(5), NGN), "cancelled", "k1"
    )
    assert seen["of_order"] == ("sales", "order", str(order))
    assert seen["at"].hour == 0 and seen["at"].microsecond == 0
    assert seen["key"] == "k1:refund"
