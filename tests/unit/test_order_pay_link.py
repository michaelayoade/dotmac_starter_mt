"""The pay link for an order shows a number and an amount, or nothing."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_billing import account_pages  # noqa: F401
from dotmac_money_flows import OrderOwed, bind_order_facts, pay_link

from tests import test_billing_isolation as b


@pytest.fixture(autouse=True)
def connected(monkeypatch):
    monkeypatch.setattr(pay_link, "usable_connection", lambda db, tenant: None)
    yield
    bind_order_facts(None)


def _bind(owing="30.00", waiting=True):
    owed = OrderOwed(
        "SO-1",
        uuid4(),
        b._money(owing),
        waiting=waiting,
        payer_addresses=("someone@example.com",),
    )
    facts = type("Facts", (), {"owed": lambda *args: owed})()
    bind_order_facts(facts)


def _purpose():
    return pay_link.order_pay_purpose("sales.pay_order", "sales_order")


def test_it_names_the_order_and_the_amount_only() -> None:
    _bind()
    shown = _purpose().show(None, uuid4(), uuid4())
    assert set(shown) == {"number", "to_pay"} == set(_purpose().fields)
    assert shown["number"] == "SO-1"


@pytest.mark.parametrize("said", [{"waiting": False}, {"owing": "0.00"}])
def test_nothing_to_pay_shows_nothing(said) -> None:
    _bind(**said)
    assert _purpose().show(None, uuid4(), uuid4()) is None


def test_nothing_is_shown_where_nobody_owns_orders() -> None:
    assert _purpose().show(None, uuid4(), uuid4()) is None
