"""A customer's own payments: what is offered, the limits and where the money
is addressed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.access_links import LinkDone, LinkRefused
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import own_payments, pay_link


def _money(value: str) -> Money:
    return Money.of(Decimal(value), currency("NGN"))


def _set(
    monkeypatch, *, on=True, least=0, most=0, connected=True, accounts=True
) -> list:
    monkeypatch.setattr(
        own_payments,
        "offered_accounts",
        stand_in(own_payments.offered_accounts, lambda *a: [{}] if accounts else []),
    )
    values = {
        "customers_add_money": on,
        "add_money_least": least,
        "add_money_most": most,
    }
    monkeypatch.setattr(own_payments, "resolve", lambda db, spec, **_: values[spec.key])

    def connection(db, tenant_id):
        if not connected:
            raise own_payments.MoneyRefused("no_provider")

    monkeypatch.setattr(own_payments, "usable_connection", connection)
    asked: list = []
    monkeypatch.setattr(
        pay_link,
        "_ask_payer",
        stand_in(
            pay_link._ask_payer,
            lambda db, tenant_id, **given: asked.append(given) or LinkDone(None),
        ),
    )
    return asked


def test_added_money_is_addressed_to_the_account(monkeypatch) -> None:
    asked = _set(monkeypatch)
    account = uuid4()
    own_payments.add_money(None, uuid4(), account, _money("5.00"), "a@example.test")
    ((given,),) = (asked,)
    assert given["target"] == f"account:{account}"
    assert given["pays_document"] is False
    assert given["theirs"] == ("a@example.test",)


@pytest.mark.parametrize("amount", ["0.00", "9.99", "100.01"])
def test_outside_the_limits_nothing_is_asked(monkeypatch, amount) -> None:
    asked = _set(monkeypatch, least=10, most=100)
    with pytest.raises(LinkRefused):
        own_payments.add_money(None, uuid4(), uuid4(), _money(amount), "a@example.test")
    assert asked == []


def test_without_a_connection_only_a_transfer_is_offered(monkeypatch) -> None:
    _set(monkeypatch, connected=False)
    offer = own_payments.add_money_offer(None, uuid4(), "NGN")
    assert (offer.online, offer.by_transfer) == (False, True)


def test_switched_off_offers_nothing(monkeypatch) -> None:
    _set(monkeypatch, on=False)
    offer = own_payments.add_money_offer(None, uuid4(), "NGN")
    assert (offer.online, offer.by_transfer) == (False, False)
    with pytest.raises(LinkRefused):
        own_payments.add_money_by_transfer(
            None, uuid4(), uuid4(), _money("5.00"), "ref", "doc"
        )


def test_without_a_named_account_no_transfer_is_offered(monkeypatch) -> None:
    _set(monkeypatch, accounts=False)
    offer = own_payments.add_money_offer(None, uuid4(), "NGN")
    assert (offer.online, offer.by_transfer) == (True, False)


def test_a_day_after_today_is_not_taken(monkeypatch) -> None:
    monkeypatch.setattr(own_payments, "resolve", lambda db, spec, **_: True)
    monkeypatch.setattr(own_payments, "company_zone", lambda db, tenant_id: UTC)
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    told: list = []
    monkeypatch.setattr(
        own_payments,
        "transfer_chosen",
        stand_in(own_payments.transfer_chosen, lambda *a, **k: told.append(k)),
    )
    with pytest.raises(LinkRefused):
        own_payments.PARTNER.target.transfer(
            None, uuid4(), uuid4(), (), _money("5.00"), "ref", "doc", tomorrow, "Bank"
        )
    assert told == []
