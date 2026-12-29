"""An instalment is paid by what really pays its invoice, once."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from dotmac_billing import MoneyOnInvoiceV1
from dotmac_collections import ArrangementStandingV1, billing_link
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in

AGREED = datetime(2026, 1, 1, tzinfo=UTC)
LATER = AGREED + timedelta(days=1)


def _run(monkeypatch, money, *, standing=(), remaining="100"):
    invoice = uuid4()
    arrangement = ArrangementStandingV1(
        uuid4(),
        "billing-account:x",
        "accepted",
        AGREED,
        "NGN",
        Decimal(remaining),
        (("dotmac-billing", f"document:{invoice}"),),
        frozenset(("dotmac-billing", ref) for ref in standing),
        frozenset(("dotmac-billing", ref) for ref in standing),
    )
    calls = []
    monkeypatch.setattr(
        billing_link,
        "arrangements_of",
        stand_in(billing_link.arrangements_of, lambda *a, **k: (arrangement,)),
    )
    monkeypatch.setattr(
        billing_link,
        "money_on_invoice",
        stand_in(billing_link.money_on_invoice, lambda *a, **k: money),
    )
    service = billing_link.PaymentArrangementService
    monkeypatch.setattr(
        service,
        "record_settlement",
        lambda db, receipt: calls.append(("paid", receipt.settled_amount.amount)),
    )
    monkeypatch.setattr(
        service,
        "reverse_settlement",
        lambda db, **kw: calls.append(("back", kw["settlement_ref"])),
    )
    billing_link.follow_instalments(
        None, scope=TenantScope(uuid4()), billing_account_id=uuid4(), at=LATER
    )
    return calls


def _money(amount, at=LATER):
    return MoneyOnInvoiceV1(uuid4(), Money(Decimal(amount), currency("NGN")), at)


def test_money_paid_after_the_agreement_counts_once(monkeypatch) -> None:
    paid = _money("40")
    ref = f"{paid.allocation_id}:40"
    assert _run(monkeypatch, (paid,)) == [("paid", Decimal("40"))]
    assert _run(monkeypatch, (paid,), standing=(ref,)) == []


def test_money_paid_before_the_agreement_does_not_count(monkeypatch) -> None:
    before = _money("40", AGREED - timedelta(days=1))
    assert _run(monkeypatch, (before,)) == []


def test_money_taken_back_stops_counting(monkeypatch) -> None:
    ref = f"{uuid4()}:40"
    assert _run(monkeypatch, (), standing=(ref,)) == [("back", ref)]


def test_no_more_counts_than_is_still_agreed(monkeypatch) -> None:
    calls = _run(monkeypatch, (_money("150"),))
    assert calls == [("paid", Decimal("100"))]
