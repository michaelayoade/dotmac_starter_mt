"""Sales composed with billing: what is declared. New tests, unrun; the money
steps themselves need billing's database and are not covered here."""

from __future__ import annotations

from dotmac_sales.billed import PAYMENT, module
from dotmac_sales.definitions import CANCEL_WARNS
from dotmac_sales.manifest import module as plain
from dotmac_sales.models import SalesOrder


def test_nobody_moves_an_orders_money_until_given() -> None:
    (right,) = (
        item for item in module.permissions if item.code == "sales.order_payment.change"
    )
    assert right.default_roles == (right.code,)


def test_sales_alone_needs_no_billing() -> None:
    assert not {"billing", "money_flows"} & set(plain.dependencies)
    assert {"billing", "money_flows"} <= set(module.dependencies)
    assert PAYMENT.model.__kind__.lifecycle.actions == ()


def test_cancelling_says_what_happens_with_the_money() -> None:
    (cancel,) = (
        action
        for action in SalesOrder.__kind__.lifecycle.actions
        if action.code == "cancel"
    )
    assert cancel.warns == CANCEL_WARNS and cancel.reason
    assert "stays set aside" in cancel.warns
