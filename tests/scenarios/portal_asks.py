"""A customer asks to pay in their portal: the company switches it on, the
customer presses, and what was queued for the provider goes out."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from dotmac_customers.models import CustomerAccount
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payments.models import PaymentAsk
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import press as press_button
from tests.scenarios.roles import FINANCE

ADDRESS = "payer@example.com"


def pressed_online(
    ctx: ListContext, code: str, record_id: UUID, action: str, **form: str
) -> None:
    """The button on the record's page: the answer is a page of its own, first
    that the payment is prepared, then the way to the provider."""
    made = press_button(ctx, code, record_id, action, **form)
    page = bytes(made.body).decode()
    assert made.status_code == 200, page
    assert "Being prepared" in page or "https://" in page, page


def portal_asks(
    cast: Cast,
    held: Held,
    send: Callable[[ListContext], None],
    press: Callable[[ListContext], None],
) -> str:
    """The reference the provider is asked under."""
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("money_flows"),
            "customers_pay_in_portal",
            "true",
            tenant_id=ctx.tenant_id,
        )
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
    with cast.outside("customer", party, ADDRESS) as ctx:
        press(ctx)
    with cast.staff("finance", FINANCE) as ctx:
        send(ctx)
    # a second press gets the same payment back, now with its page
    with cast.outside("customer", party, ADDRESS) as ctx:
        press(ctx)
    with cast.staff("finance", FINANCE) as ctx:
        ask = ctx.db.scalars(select(PaymentAsk)).one()
        return str(ask.reference)
