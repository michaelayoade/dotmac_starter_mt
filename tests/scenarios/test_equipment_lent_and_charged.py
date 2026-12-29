"""A numbered device used on a visit without an order stays the company's: its
cost is booked once when it leaves stock and the customer is charged nothing.
The accountant then charges it by hand at a price they type, which a prepaid
customer's money must cover, and the device is marked sold.

Between the two the device is given to the service; the service ends and the sold
device is not asked back. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_customers.models import CustomerAccount
from dotmac_inventory.models import Item
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service as pon
from dotmac_pon_access.contracts import Owner
from dotmac_pon_access.models import Ont
from sqlalchemy import func, select

from tests.scenarios.books import open_account
from tests.scenarios.first_device import ends_the_service, gives
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import RECEIVE, SETUP, STOCK_SETUP, of
from tests.scenarios.selling import _pay
from tests.scenarios.service_of import make_service

PLANNER = ("planner", "planner")
STORES = ("store keeper", "stores")
NETWORK = ("network operator", "network_operator")
ACCOUNTANT = ("accountant", "accountant")
COST = Decimal("50.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _pays(cast: Cast, held: Held, key: str, amount: str) -> None:
    """Money arriving from the provider, each with its own reference."""
    arrived = Held(ids=held.ids)
    held.ids["pay_amount"] = amount
    with cast.staff("walk money", of(RECEIVE)) as ctx:
        _pay(ctx, arrived, f"{key}:{amount}")


def _stock(cast: Cast, held: Held, key: str, used: str, kept: str) -> None:
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        accounts = {
            name: open_account(ctx, held, name, group)
            for name, group in (
                ("stock_account", "asset"),
                ("cost_account", "cost"),
                ("intake_account", "owed"),
                ("adjustment_account", "cost"),
                ("difference_account", "cost"),
            )
        }
        make(
            ctx,
            held,
            f"{key}:posting",
            "posting",
            "stock_posting",
            given={"name": "Stock", "books": "true", **accounts},
        )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"track_serials": "true"},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
    unused = dict.fromkeys(("lot", "lot_code", "serial", "place", "reservation"), "")
    with cast.acting(*STORES) as ctx:
        line = {
            "item": held.ids["item"],
            "quantity": "2",
            "unit_cost": str(COST),
            "serial_numbers": f"{used}\n{kept}",
            **unused,
        }
        make(
            ctx,
            held,
            f"{key}:receive",
            "receipt",
            "stock_movement",
            given={
                "movement": "receipt",
                "happened_on": ctx.now.date().isoformat(),
                "to_warehouse": held.ids["warehouse"],
                "from_warehouse": "",
            },
            lines={"stock_movement_line": [line]},
        )
        act(ctx, held, f"{key}:book", "receipt", "stock_movement", "book")


def _documents(ctx: object, held: Held) -> int:
    return ctx.db.scalar(  # type: ignore[attr-defined]
        select(func.count())
        .select_from(BillingDocument)
        .where(
            BillingDocument.billing_account_id == UUID(held.ids["account_of_customer"])
        )
    )


def _drafts(ctx: object, held: Held) -> int:
    model = kind("invoice_draft").model
    return ctx.db.scalar(  # type: ignore[attr-defined]
        select(func.count())
        .select_from(model)
        .where(model.billing_account_id == UUID(held.ids["account_of_customer"]))
    )


@pytest.mark.journey("J2", "J49", "J55")
def test_a_device_is_lent_and_then_sold_by_hand(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    used, kept = f"EQ-{held.run[:8]}".upper(), f"KEPT-{held.run[:8]}".upper()
    invoiced(cast, held, key, "prepaid", charged=False)
    _stock(cast, held, key, used, kept)
    service = make_service(cast, held, key)

    with cast.acting(*PLANNER) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "customer_id": str(party),
                "warehouse_id": held.ids["warehouse"],
            },
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        piece = {"item_code": sku, "quantity": "1", "serial_numbers": used}
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=piece)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    with cast.acting(*PLANNER) as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")

    # out of stock at its cost, booked once; the customer is charged nothing
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, held.ids["own:cost_account"]) == COST
        assert balance(ctx, held.ids["own:stock_account"]) == COST
        assert _documents(ctx, held) == 0, "an invoice was made of a lent device"
        assert _drafts(ctx, held) == 0, "a draft was made of a lent device"

    with cast.acting(*NETWORK) as ctx:
        make(
            ctx,
            held,
            f"{key}:device",
            "device",
            "customer_device",
            given={
                "device_kind": "router",
                "serial_number": used,
                "vendor_family": "Made",
            },
        )
    with cast.acting(*NETWORK) as ctx:
        row = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert row.visit_id == UUID(held.ids["visit"]), "it does not name the visit"
        assert pon.whose(ctx.db, ctx.tenant_id, used) is Owner.LENT
    gives(cast, held, key, service, used)

    # charged by hand: a prepaid customer's money has to cover it
    _pays(cast, held, key, "10000.00")
    with cast.acting(*ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:draft",
            "draft",
            "invoice_draft",
            given={
                "billing_account_id": held.ids["account_of_customer"],
                "note": "The device used on the visit",
                "invoice_date": "",
                "due_date": "",
                "series_code": "",
            },
            lines={
                "invoice_draft_line": [
                    {
                        "tax_category": "std",
                        "price_includes_tax": "false",
                        "what_for": "equipment",
                        "description": "One router",
                        "quantity": "1",
                        "price": "25000.00",
                        "discount": "",
                        "period_from": "",
                        "period_to": "",
                    }
                ]
            },
        )
        revenue = balance(ctx, held.ids["account:revenue"])
    with cast.acting(*ACCOUNTANT) as ctx, pytest.raises(ActionRefused) as refused:
        act(ctx, held, f"{key}:too-soon", "draft", "invoice_draft", "issue")
    assert refused.value.word is not None
    assert "does not cover it" in refused.value.word.default
    with cast.acting(*ACCOUNTANT) as ctx:
        assert _documents(ctx, held) == 0, "issued without the money"
        assert balance(ctx, held.ids["account:revenue"]) == revenue
    _pays(cast, held, key, "20000.00")
    with cast.acting(*ACCOUNTANT) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.acting(*ACCOUNTANT) as ctx:
        total = ctx.db.scalars(
            select(BillingDocument.grand_total).where(
                BillingDocument.billing_account_id
                == UUID(held.ids["account_of_customer"])
            )
        ).one()
        assert total == Decimal("26875.00")
        assert revenue - balance(ctx, held.ids["account:revenue"]) == Decimal(
            "25000.00"
        )
        assert balance(ctx, held.ids["account:customer_credit"]) == Decimal(
            "-3125.00"
        ), "3,125.00 of their money is left"
        assert balance(ctx, held.ids["account:receivable"]) == 0, "prepaid owes"
        assert balance(ctx, held.ids["own:cost_account"]) == COST, "cost booked twice"

    with cast.acting(*NETWORK) as ctx:
        item = kind("customer_device")
        version = item.kind.declared.spec.version
        save(
            ctx,
            item,
            held.ids["device"],
            {"owner": "sold"},
            {},
            version.read(ctx, held.ids["device"]),
            key=f"{key}:sold",
        )
    with cast.acting(*NETWORK) as ctx:
        assert pon.whose(ctx.db, ctx.tenant_id, used) is Owner.SOLD

    # the service ends: a sold device stays theirs and is not asked back
    ends_the_service(cast, held, key, service)
    with cast.acting(*NETWORK) as ctx:
        row = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert row.service_ended_at is not None, "the device missed the end"
        assert row.due_back_since is None, "a sold device is asked back"
