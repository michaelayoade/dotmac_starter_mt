"""A customer adds money to their account from their portal, and what they owe
is paid from it. A prepaid renewal paid from the portal is walked in
test_prepaid_top_up. Written new, not run."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from dotmac_kernel.lists import ListContext

from tests.scenarios import portal_asks as portal_asks_of
from tests.scenarios.invoiced import TOTAL
from tests.scenarios.journey import Held, broken_off, kind
from tests.scenarios.people import Cast
from tests.scenarios.portal_asks import portal_asks, pressed_online
from tests.scenarios.test_online_payment import cast as online_cast
from tests.scenarios.test_online_payment import paid_online

#: The fixture of the online payment walk: it seals what the provider sends.
cast = online_cast


def _asks(cast: Cast, held: Held, key: str, send: Callable[[ListContext], None]) -> str:
    account = UUID(held.ids["account_of_customer"])
    code = kind("billing_account").code
    return portal_asks(
        cast,
        held,
        send,
        lambda ctx: pressed_online(ctx, code, account, "add_money", set_amount=TOTAL),
    )


@pytest.mark.journey("J35")
def test_a_customer_adds_money_from_the_portal(cast: Cast) -> None:
    # the first press, broken off after every write, leaves no ask
    with broken_off(portal_asks_of, "press_button", lambda args, kwargs: True):
        paid_online(cast, _asks)
