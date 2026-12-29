"""A provider's payout in the books (D-607). Written with the change; not yet run."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import payout_bookings, provider_losses
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.testing.stand_ins import stand_in


def _payout(**more):
    said = {
        "payout_id": uuid4(),
        "provider_type": "paystack",
        "reference": "PO-1",
        "currency": "NGN",
        "paid_on": date(2026, 3, 10),
        "net": Decimal("97000"),
        "lines": (("P-1", Decimal("100000")),),
        "taken_off": Decimal("1500"),
        "bank_ref": "GTB",
        "actor_ref": "someone",
        **more,
    }
    return payout_bookings.BookPayout(**said)


@pytest.fixture
def held(monkeypatch):
    monkeypatch.setattr(payout_bookings, "company_currency", lambda *a: "NGN")
    monkeypatch.setattr(
        payout_bookings,
        "_held_by_provider",
        stand_in(payout_bookings._held_by_provider, lambda *a: None),
    )
    monkeypatch.setattr(payout_bookings, "resolve_value", lambda *a, **k: 5)


def test_what_the_provider_kept_is_the_fee(held) -> None:
    gross, fee = payout_bookings._figures(None, uuid4(), _payout())
    assert (gross, fee) == (Decimal("100000"), Decimal("1500"))


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ({"net": Decimal("99000")}, "payout_does_not_add_up"),
        ({"net": Decimal("80000")}, "payout_keeps_too_much"),
        ({"currency": "USD"}, "payout_foreign"),
    ],
)
def test_what_is_not_explained_waits(held, said, why) -> None:
    with pytest.raises(BillingRuleViolation) as refused:
        payout_bookings._figures(None, uuid4(), _payout(**said))
    assert refused.value.code == f"billing.{why}"


def test_the_entry_is_bank_fee_and_provider() -> None:
    provider = [["source", "payments:paystack"]]
    row = SimpleNamespace(
        paid_on=date(2026, 3, 10),
        currency="NGN",
        lines=[
            ["", "cash", "97000", "0", [["destination", "GTB"]]],
            ["", "provider_fee", "1500", "0", provider],
            ["", "cash", "0", "98500", provider],
        ],
    )
    entry = payout_bookings.entry_of(row)
    assert entry.may_post_later
    assert sum(line.debit for line in entry.lines) == Decimal("98500")
    assert sum(line.credit for line in entry.lines) == Decimal("98500")


def test_money_paid_back_for_failed_refunds_comes_with_the_payout(held) -> None:
    said = _payout(brought_back=Decimal("10000"), net=Decimal("107000"))
    gross, fee = payout_bookings._figures(None, uuid4(), said)
    assert (gross, fee) == (Decimal("100000"), Decimal("1500"))


def test_a_payout_may_be_only_money_paid_back(held) -> None:
    only = _payout(
        lines=(),
        taken_off=Decimal(0),
        brought_back=Decimal("10000"),
        net=Decimal("10000"),
    )
    assert payout_bookings._figures(None, uuid4(), only) == (Decimal(0), Decimal(0))
    with pytest.raises(BillingRuleViolation) as refused:
        payout_bookings._figures(
            None,
            uuid4(),
            _payout(
                lines=(),
                taken_off=Decimal(0),
                brought_back=Decimal("10000"),
                net=Decimal("9900"),
            ),
        )
    assert refused.value.code == "billing.payout_does_not_add_up"


def test_a_loss_its_returns_entry_carries_is_on_neither_list(monkeypatch) -> None:
    """D-2505: that entry is taken back by a posting of its own."""
    asked = []
    monkeypatch.setattr(
        provider_losses,
        "orders_of",
        stand_in(
            provider_losses.orders_of,
            lambda db, tenant_id, kind, action, made: (list(made), []),
        ),
    )
    db = SimpleNamespace(scalars=lambda query: asked.append(str(query)) or [])
    assert provider_losses.kept(db, uuid4(), None) == []
    assert provider_losses.ended(db, uuid4()) == []
    assert len(asked) == 2
    assert all("posting_group_id IS NULL" in query for query in asked)


# To be written on a database (PostgreSQL): booked once; a payment not booked to
# the provider waits; taken back reverses first and frees the payout; an app
# without books sends it in the day's total and its taking back after; more
# taken off than was given back waits; a bank line already accounted for waits.
