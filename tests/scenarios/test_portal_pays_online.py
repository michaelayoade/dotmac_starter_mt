"""A customer pays their invoice online from their own portal. Written new,
not run."""

from __future__ import annotations

import json
from collections.abc import Callable
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.lists import ListContext
from sqlalchemy import select

from tests.scenarios import portal_asks as portal_asks_of
from tests.scenarios.journey import Held, broken_off, kind
from tests.scenarios.people import Cast
from tests.scenarios.portal_asks import portal_asks, pressed_online
from tests.scenarios.test_online_payment import cast as online_cast
from tests.scenarios.test_online_payment import paid_online
from tests.scenarios.test_transfer_proof import invoice_of

#: The fixture of the online payment walk: it seals what the provider sends.
cast = online_cast


def _asks(cast: Cast, held: Held, key: str, send: Callable[[ListContext], None]) -> str:
    code = kind("billing_invoice").code
    return portal_asks(
        cast,
        held,
        send,
        lambda ctx: pressed_online(ctx, code, invoice_of(ctx, held), "pay"),
    )


@pytest.mark.journey("J34")
def test_a_customer_pays_an_invoice_from_the_portal(cast: Cast) -> None:
    # the first press, broken off after every write, leaves no ask
    with broken_off(portal_asks_of, "press_button", lambda args, kwargs: True):
        paid_online(cast, _asks)


def _ticks(
    cast: Cast, held: Held, key: str, send: Callable[[ListContext], None]
) -> str:
    """Every open invoice is ticked on the account's own page. With none ticked
    the press is refused and no payment is prepared."""
    code = kind("billing_account").code
    account = UUID(held.ids["account_of_customer"])

    def press(ctx: ListContext) -> None:
        none = portal_asks_of.press_button(ctx, code, account, "pay", set_invoices="[]")
        page = bytes(none.body).decode()
        assert "Being prepared" not in page and "https://" not in page, page
        invoices = ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.billing_account_id == account
            )
        )
        ticked = json.dumps([str(one) for one in invoices])
        pressed_online(ctx, code, account, "pay", set_invoices=ticked)

    return portal_asks(cast, held, send, press)


@pytest.mark.journey("J34")
def test_a_customer_pays_two_invoices_at_once(cast: Cast) -> None:
    """One ask of 215.00, and nothing is left open of either invoice."""
    with broken_off(
        portal_asks_of,
        "press_button",
        lambda args, kwargs: kwargs["set_invoices"] != "[]",
    ):
        paid_online(cast, _ticks, invoices=2)
