"""A device sold under a sales order and fitted by a visit: the order bills it,
the visit nothing.

Sales quotes the device to a new lead as a priced line and records the
acceptance by phone; the receivables clerk takes the money; sales invoices the
order. The field technician records the device used on the installation visit,
and the planner's approval takes it out of the store: the line is typed, so the
store is not told of the sale. Where the line names the stock item ("Add an
item"), accepted and paid, the store holds it for the order, and the storekeeper
prepares and books its delivery. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_inventory import sold
from dotmac_inventory.events import SoldLineArgs
from dotmac_inventory.models import (
    Item,
    StockDemand,
    StockDocument,
    StockDocumentLine,
)
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales import billed
from dotmac_sales.models import Quote, SalesOrder
from sqlalchemy import select

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import arrives, fresh
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.selling import PRICE
from tests.scenarios.test_equipment_is_installed import _receive, stock_setup_hired
from tests.scenarios.test_stock_transfer import _held_at

_DEVICE = "Made-up router"
#: Two are received at this each.
_COST = Decimal("50.00")


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


def _money(cast: Cast, held: Held) -> tuple[Decimal, ...]:
    with cast.acting("accountant", "accountant") as ctx:
        return tuple(
            balance(ctx, held.ids[f"account:{name}"])
            for name in ("cash", "revenue", "customer_credit")
        )


def _invoices(cast: Cast, account: UUID) -> list[tuple[UUID, Decimal]]:
    with cast.acting("accountant", "accountant") as ctx:
        return [
            (one.id, one.grand_total)
            for one in ctx.db.scalars(
                select(BillingDocument).where(
                    BillingDocument.billing_account_id == account
                )
            )
        ]


def _pays(cast: Cast, held: Held, key: str, total: Decimal) -> None:
    """Paid first, then invoiced: prepaid never owes."""
    with cast.acting("receivables clerk", "receivables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:deposit",
            "deposit",
            "order_payment",
            given={
                "order_id": held.ids["order"],
                "step": "deposit",
                "amount": str(total),
                "received_reference": f"R-{held.run[:8]}",
                "deposit_id": "",
                "refund_reason": "",
                "why_another": "",
                "why_after_bounce": "",
            },
        )
    cast.run_job("sales", "confirm_paid_orders")


@pytest.mark.journey("J2", "J49", "J51", "J55", "J56")
def test_the_order_bills_the_device_and_the_visit_nothing(
    company: tuple[Cast, Held],
) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
    before = _money(cast, held)

    # sold: a line of the quote, accepted on the telephone
    _, party = arrives(cast, held)
    with cast.acting("sales person", "sales") as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={"lead_id": held.ids["lead"], "customer_id": "", "currency": "NGN"},
            lines={
                "quote_line": [
                    {
                        "description": _DEVICE,
                        "quantity": "1",
                        "unit_price": PRICE,
                        "line_kind": "other",
                        "for_line": "",
                    }
                ]
            },
        )
    quote = UUID(held.ids["quote"])
    with cast.acting("sales person", "sales") as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.acting("sales person", "sales") as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "phone", "somebody_else": "true"},
        )
    with cast.acting("sales person", "sales") as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        held.ids["order"] = str(order.id)
        total = order.total
        assert total == Decimal(PRICE), "the order is not the device's price"
        account = ctx.db.scalars(
            select(BillingAccount.id).where(
                BillingAccount.customer_id == UUID(str(order.customer_ref))
            )
        ).one()

    _pays(cast, held, key, total)
    with cast.acting("sales person", "sales") as ctx:
        carry_out(
            ctx, SalesOrder, "charge", UUID(held.ids["order"]), key=f"{key}:charge"
        )
    billed_once = _invoices(cast, account)
    assert [amount for _, amount in billed_once] == [total], "not billed once"
    with cast.acting("sales person", "sales") as ctx:
        order = ctx.db.get(SalesOrder, UUID(held.ids["order"]))
        assert billed._said(ctx.db, ctx.tenant_id, order) == "Paid"
    paid = _money(cast, held)
    cash, revenue, credit = (now - then for now, then in zip(paid, before, strict=True))
    assert (cash, revenue, credit) == (total, -total, 0), "the ledger disagrees"

    # fitted: the visit takes the device out of the store and bills nothing
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "work_type": "installation",
                "customer_id": str(party),
                "warehouse_id": held.ids["warehouse"],
            },
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
    with cast.acting("technician", "field_technician") as ctx:
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        used = {"item_code": sku, "quantity": "1"}
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    with cast.acting("planner", "planner") as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 1, "the device is still in store"
    with cast.acting("accountant", "accountant") as ctx:
        assert balance(ctx, held.ids["own:cost_account"]) == _COST
    assert _invoices(cast, account) == billed_once, "the visit billed something"
    assert _money(cast, held) == paid, "the visit moved the customer's money"

    with cast.outside("customer", party) as ctx:
        sees(ctx, "billing_invoice", billed_once[0][0])


def _store_hears_of_the_sale(cast: Cast) -> None:
    """The task inventory declares for a sold line, as its runner starts it."""
    with tenant_session(cast.engine, cast.organisation) as db:
        for event in db.scalars(
            select(OutboxEvent).where(
                OutboxEvent.event_type == "sales.order_line.sold.v1"
            )
        ).all():
            with job_run("inventory.take_sold"):
                sold.take_sold(
                    db,
                    SoldLineArgs.model_validate(event.payload),
                    SimpleNamespace(tenant_id=cast.organisation),
                )


@pytest.mark.journey("J55", "J56", "E13")
def test_a_sold_item_is_held_and_handed_over(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku

    arrives(cast, held)
    with cast.acting("sales person", "sales") as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={"lead_id": held.ids["lead"], "customer_id": "", "currency": "NGN"},
        )
    quote = UUID(held.ids["quote"])
    with cast.acting("sales person", "sales") as ctx:
        carry_out(
            ctx,
            Quote,
            "add_item",
            quote,
            key=f"{key}:item-line",
            values={"item": sku, "quantity": "1", "price": PRICE},
        )
    with cast.acting("sales person", "sales") as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.acting("sales person", "sales") as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "phone", "somebody_else": "true"},
        )
    with cast.acting("sales person", "sales") as ctx:
        placed = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        order, total = placed.id, placed.total
        held.ids["order"] = str(order)
    _store_hears_of_the_sale(cast)
    with cast.acting("store", "stores") as ctx:
        assert (
            ctx.db.scalars(
                select(StockDemand).where(StockDemand.order_id == order)
            ).all()
            == []
        ), "nothing is held before it is paid"
    _pays(cast, held, key, total)
    _store_hears_of_the_sale(cast)

    with cast.acting("store", "stores") as ctx:
        demand = ctx.db.scalars(
            select(StockDemand).where(StockDemand.order_id == order)
        ).one()
        held.ids["demand"], line = str(demand.id), demand.line_id
        rows = sold.reservations(ctx.db, ctx.tenant_id, line)
        assert sold.held(rows) == 1, "nothing is held for the order"
        act(
            ctx,
            held,
            f"{key}:prepare",
            "demand",
            "stock_demand",
            "prepare_delivery",
        )
    with cast.acting("store", "stores") as ctx:
        held.ids["delivery"] = str(
            ctx.db.scalars(
                select(StockDocument.id)
                .join(
                    StockDocumentLine,
                    StockDocumentLine.document == StockDocument.id,
                )
                .where(
                    StockDocument.caused_by_kind == sold.CAUSE,
                    StockDocumentLine.cause_line == str(line),
                )
            ).one()
        )
        act(ctx, held, f"{key}:book", "delivery", "stock_movement", "book")
    with cast.acting("store", "stores") as ctx:
        rows = sold.reservations(ctx.db, ctx.tenant_id, line)
        assert (sold.held(rows), sold.delivered(rows)) == (0, 1), "not handed over"
        assert _held_at(ctx, held, "warehouse") == 1, "the item is still in store"
    with cast.acting("accountant", "accountant") as ctx:
        assert balance(ctx, held.ids["own:cost_account"]) == _COST
