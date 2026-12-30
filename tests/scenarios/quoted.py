"""A quote with a plan on it, and what its sale starts. Staff choose the plan on
the draft quote ('Add a plan'); accepting says each line was sold, and the
subscription is made from the line. The account is opened by a person before the
relay delivers. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_sales.models import Quote, SalesOrder
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.settings import SOLD_TAX_CATEGORY
from dotmac_subscriptions.sold import SALE_SOURCE, line_sold
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.relaying import relay

SOLD = "sales.order_line.sold.v1"


def quoted(cast: Cast, held: Held, key: str, customer: str = "") -> None:
    """A draft quote with ``held``'s plan on it: to the lead of ``held``, or to
    the ``customer`` account named."""
    with cast.acting("the seller", "sales") as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={
                "lead_id": "" if customer else held.ids["lead"],
                "customer_id": customer,
                "currency": "NGN",
            },
        )
    with cast.acting("the seller", "sales") as ctx:
        carry_out(
            ctx,
            Quote,
            "add_plan",
            UUID(held.ids["quote"]),
            key=f"{key}:plan-line",
            values={"plan": held.ids["plan"], "quantity": "1"},
        )


def tax_category_of_a_sold_plan(cast: Cast, held: Held) -> None:
    """Set once by the company: a quote's plan line names no VAT category."""
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db,
            SOLD_TAX_CATEGORY.domain,
            SOLD_TAX_CATEGORY.key,
            held.ids.get("tax_category", "none"),
            tenant_id=cast.organisation,
        )


def order_is_paid(cast: Cast, held: Held, key: str) -> None:
    """The clerk takes the whole price for the order and the sales' own job
    confirms it: only then is anything told as sold."""
    order = UUID(held.ids["order"])
    with cast.acting("the seller", "sales") as ctx:
        total = ctx.db.get(SalesOrder, order).total
    with cast.acting("receivables clerk", "receivables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:deposit",
            "deposit",
            "order_payment",
            given={
                "order_id": str(order),
                "step": "deposit",
                "amount": f"{total:.2f}",
                "received_reference": f"R-{held.run[:8]}",
                "deposit_id": "",
                "refund_reason": "",
                "why_another": "",
                "why_after_bounce": "",
            },
        )
    cast.run_job("sales", "confirm_paid_orders")
    with cast.acting("the seller", "sales") as ctx:
        status = ctx.db.get(SalesOrder, order).status
        assert status == "confirmed", f"paid, and the order is {status}"


def sale_starts_the_service(cast: Cast, held: Held) -> None:
    """The relay delivers the sold line: the subscription is made from it."""
    tax_category_of_a_sold_plan(cast, held)
    relay(cast, SOLD, line_sold)
    with cast.staff("relay", frozenset()) as ctx:
        held.ids["subscription"] = str(
            ctx.db.scalars(
                select(SubscriptionContract.id).where(
                    SubscriptionContract.tenant_id == ctx.tenant_id,
                    SubscriptionContract.source_code == SALE_SOURCE,
                    SubscriptionContract.customer_id == UUID(held.ids["customer"]),
                )
            ).one()
        )
