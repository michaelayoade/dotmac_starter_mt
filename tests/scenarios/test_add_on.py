"""A customer adds something on top of their service, from tomorrow, and it is
charged with the service next time: by the run, on the day after and 32 days on,
with charging switched on as a test installation may.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_subscriptions.models import (
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
    SubscriptionContractLine,
)
from sqlalchemy import select

from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press
from tests.scenarios.roles import ADD_ON, PRICE_PLAN, SETUP, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE, _pay

#: The add-on's price for one period.
EXTRA = Decimal("10.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J21")
def test_an_add_on_is_bought(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    with cast.staff("setup", SETUP) as ctx:
        open_ahead(ctx, held, 33, f"{key}:ahead")
    today = datetime.now(UTC).date()
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        make(
            ctx,
            held,
            f"{key}:extra",
            "extra",
            "plan",
            given={
                "name": f"Made-up extra {held.run[:8]}",
                "code": f"extra-{held.run[:8]}",
                "is_add_on": "true",
                "price_is": "catalog_price",
                "amount": "10.00",
                "currency": "NGN",
                "on_sale_from": today.isoformat(),
            },
        )
    with cast.staff("desk", of(ADD_ON)) as ctx:
        price = ctx.db.scalars(
            select(OfferVersionPrice.id)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == UUID(held.ids["extra"]),
            )
        ).one()
        carry_out(
            ctx,
            SubscriptionContract,
            "add_add_on",
            UUID(held.ids["subscription"]),
            key=f"{key}:add",
            values={
                "add_on": str(price),
                "quantity": "1",
                "from_day": (today + timedelta(days=1)).isoformat(),
                "why": "Asked for it",
            },
        )
    _charged_next_time(cast, held, key)


@pytest.mark.journey("J21")
def test_a_customer_adds_one_themselves(cast: Cast, reaches_nobody: None) -> None:
    """The company ticks the add-on for customers and switches this on; the
    customer asks in their portal, reads the price and agrees it there."""
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    with cast.staff("setup", SETUP) as ctx:
        # the walk charges again 32 days ahead
        open_ahead(ctx, held, 33, f"{key}:ahead")
    code = f"extra-{held.run[:8]}"
    today = datetime.now(UTC).date()
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        make(
            ctx,
            held,
            f"{key}:extra",
            "extra",
            "plan",
            given={
                "name": f"Made-up extra {held.run[:8]}",
                "code": code,
                "is_add_on": "true",
                "customers_may_choose": "true",
                "price_is": "catalog_price",
                "amount": "10.00",
                "currency": "NGN",
                "on_sale_from": today.isoformat(),
            },
        )
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("service_changes"),
            "portal.add_ons",
            "true",
            tenant_id=ctx.tenant_id,
        )
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
    changes = kind("change_request")
    with cast.outside("customer", party) as ctx:
        asked = create_own(
            ctx,
            changes,
            {"requested_offer_reference": f"{service} +{code}"},
            uuid4().hex,
        )
        price = ctx.db.get(ServiceChangeRequest, asked).price_said
        assert "10" in price, price
    with cast.outside("customer", party) as ctx:
        said = press(ctx, changes.code, asked, "confirm", set_agreed=price)
        assert said.status_code == 303, bytes(said.body).decode()
    with cast.staff("desk", of(ADD_ON)) as ctx:
        added = ctx.db.scalars(
            select(SubscriptionContractLine.id).where(
                SubscriptionContractLine.tenant_id == ctx.tenant_id,
                SubscriptionContractLine.add_on.is_(True),
            )
        ).all()
        assert added, "the add-on was not added"
    _charged_next_time(cast, held, key)


def _charged_next_time(cast: Cast, held: Held, key: str) -> None:
    """Money is there. The add-on's first period is charged the day after; 32
    days on, the next period of the service and of what was added on top."""

    def stands() -> tuple[Decimal, Decimal, Decimal, int]:
        """Earned, unused credit, owed, periods charged: each its own invoice."""
        charged = periods(cast, held)
        invoices = {one.invoice_id for one in charged if one.invoice_id}
        assert len(invoices) == len(charged), charged
        with cast.acting("accountant", "accountant") as ctx:
            return (
                -balance(ctx, held.ids["account:revenue"]),
                -balance(ctx, held.ids["account:customer_credit"]),
                balance(ctx, held.ids["account:receivable"]),
                len(charged),
            )

    held.ids["pay_amount"] = "500.00"
    with cast.acting("accountant", "accountant") as ctx:
        _pay(ctx, held, f"{key}:next_money")
    plan = Decimal(PRICE)
    assert stands() == (plan, Decimal("500.00"), 0, 1)

    # tomorrow: the add-on alone
    first = (plan + EXTRA, Decimal("500.00") - EXTRA, 0, 2)
    for _ in range(2):
        run_charges(cast, later=timedelta(days=1))
        assert stands() == first

    # 32 days on: the second period of the plan and of the add-on
    second = (2 * (plan + EXTRA), Decimal("500.00") - plan - 2 * EXTRA, 0, 4)
    for _ in range(2):
        run_charges(cast, later=timedelta(days=32))
        assert stands() == second
