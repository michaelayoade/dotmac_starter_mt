"""A customer leaves: asks to end in the portal, keeps the service, is ended by
the office; unused days come back, the closing statement goes out and the
account is closed. One person per job, each with only their own rights.

The service is the one the services' own job made, installed with a device at
the customer's. At the end nothing may be left open: the server shuts the login,
a visit is drafted to fetch the device, the unused money is paid back, the
customer is closed and their sign-in ends. The first month is charged by the
run with charging switched on; a month later the run asks nothing more.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_customers.models import CustomerAccount
from dotmac_kernel import portal_auth
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_network_access.models import AccessLogin
from dotmac_services.events import subscription_status
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.books import open_ahead, open_books
from tests.scenarios.charging_pressed import (
    charged_by_run,
    periods,
    run_charges,
)
from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import _internet_plan, login_of
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, balance, pressable, sees
from tests.scenarios.relaying import relay
from tests.scenarios.roles import (
    FINANCE,
    FRONT,
    LEAVING,
    NETWORK,
    SERVICE_DESK,
    SETUP,
)
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _pay,
    _subscribe,
    _tax_code,
    _terms,
    new_customer,
)
from tests.scenarios.test_credit_note import _paid_back_to_the_bank


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
@pytest.mark.journey("J8")
def test_a_customer_leaves(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"

    # a customer of some weeks: a paid, charged, running service with a login
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _internet_plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP | {"subscriptions.plan_family.write"}) as ctx:
            step(ctx, held, f"{key}:{name}")
    company_and_area(cast, held, f"{key}:company")
    with cast.staff("setup", SETUP) as ctx:
        # the run is made again 32 days ahead
        open_ahead(ctx, held, 33, f"{key}:ahead")
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Leaver {held.run[:8]}",
            email=f"leaver-{held.run[:8]}@example.com",
            area=held.ids["area"],
        )
        held.ids["customer"], party = str(opened.account.id), opened.account.party_id
        # their portal sign-in, given by the command the portals page calls
        portal_auth.give_access(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience="customer",
            party_id=party,
            email=f"leaver-{held.run[:8]}@example.com",
        )
    for name, step in (
        ("account", _account),
        ("subscribe", _subscribe),
        ("activate", _activate),
    ):
        with cast.staff("front", FRONT) as ctx:
            step(ctx, held, f"{key}:{name}")
    # the services' own job makes the service (the plan's family needs one);
    # the office says it is installed, with the device that was left there
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    device = f"CPE{held.run[:8]}".upper()
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        row = ctx.db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()
        service = row.id
        held.ids["service"] = str(service)
        act(
            ctx,
            held,
            f"{key}:installed",
            "service",
            "service",
            "installed",
            values={"device": device, "why": "Fitted on the visit"},
        )
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    with cast.staff("network", NETWORK) as ctx:
        login = login_of(ctx, service)
        held.ids["login"], username = str(login.id), login.username
        assert ctx.db.get(ServiceInstance, service).activated_at, "not started"
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:pay")
    charged_by_run(cast, held, key)
    subscription = UUID(held.ids["subscription"])
    today = datetime.now(UTC).date().isoformat()

    def contract(ctx):  # type: ignore[no-untyped-def]
        return ctx.db.get(SubscriptionContract, subscription, populate_existing=True)

    # 1. the customer asks to end, sees the day, and may keep the service
    with cast.outside("customer", party) as ctx:
        sees(ctx, "subscription", subscription)
        carry_out(
            ctx,
            SubscriptionContract,
            "ask_to_end",
            subscription,
            key=f"{key}:ask",
            values={"last_day": today},
        )
    with cast.outside("customer", party) as ctx:
        assert contract(ctx).planned_on is not None, "the end day is not shown"
        assert "withdraw_end" in pressable(ctx, "subscription", subscription)
        carry_out(
            ctx, SubscriptionContract, "withdraw_end", subscription, key=f"{key}:keep"
        )
    with cast.staff("front", FRONT) as ctx:
        assert contract(ctx).planned_on is None, "the end is still planned"

    # 2. the office ends it
    with cast.staff("front", LEAVING) as ctx:
        carry_out(
            ctx,
            SubscriptionContract,
            "end",
            subscription,
            key=f"{key}:end",
            reason="Leaving",
        )
    with cast.outside("customer", party) as ctx:
        assert str(contract(ctx).status) == "cancelled"
    relay(cast, "subscriptions.contract.status.v1", subscription_status)

    # 3. the day job gives the unused days back
    cast.run_job("services", "run_services")
    cast.run_job("subscriptions", "credit_unused_days")
    with cast.staff("finance", FINANCE) as ctx:
        assert (
            -Decimal(PRICE) < balance(ctx, held.ids["account:revenue"]) <= 0
        ), "no unused day came back"
        assert (
            balance(ctx, held.ids["account:customer_credit"]) < 0
        ), "the customer is owed nothing"
        sees(ctx, "billing_account", held.ids["account_of_customer"])

    run(cast, far)
    said = far.logins(username)
    assert said and not on(said[-1]), "the ended service is not shut at the server"

    # 4. the device is collected
    with cast.staff("front", FRONT) as ctx:
        drafted = ctx.db.scalar(
            select(WorkOrder.id).where(
                WorkOrder.tenant_id == ctx.tenant_id,
                WorkOrder.customer_id == party,
            )
        )
        assert drafted, "no visit drafted to collect the device"

    # 5. final bill and closing statement; the unused money is paid back
    with cast.staff("front", LEAVING) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "closing",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:closing",
        )
    with cast.staff("finance", FINANCE) as ctx:
        unused = -balance(ctx, held.ids["account:customer_credit"])
    _paid_back_to_the_bank(cast, held, f"{key}:back", paid=unused)

    # 6. the customer is closed
    with cast.staff("front", FRONT) as ctx:
        carry_out(
            ctx,
            CustomerAccount,
            "close",
            UUID(held.ids["customer"]),
            key=f"{key}:close",
            reason="Leaving",
        )

    # nothing left open
    with cast.staff("finance", FINANCE) as ctx:
        account = ctx.db.get(CustomerAccount, UUID(held.ids["customer"]))
        assert account.status.value == "closed", "the customer is not left closed"
        assert balance(ctx, held.ids["account:customer_credit"]) == 0, "still owed"
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 7, 9, 12})
    with cast.staff("network", NETWORK) as ctx:
        login = ctx.db.get(AccessLogin, UUID(held.ids["login"]))
        assert login.retired_at, "the login is not retired at the end"
    with cast.staff("front", FRONT) as ctx:  # closing ends their sign-in
        who = {"tenant_id": ctx.tenant_id, "audience": "customer"}
        assert portal_auth.access_of_party(ctx.db, **who, party_id=party) is None

    # a month later the run charges the closed account nothing
    def stands() -> tuple:
        with cast.staff("finance", FINANCE) as ctx:
            papers = ctx.db.scalars(
                select(BillingDocument.id).where(
                    BillingDocument.billing_account_id
                    == UUID(held.ids["account_of_customer"])
                )
            ).all()
            return len(papers), *(
                balance(ctx, held.ids[f"account:{name}"])
                for name in ("cash", "revenue", "receivable", "customer_credit")
            )

    before = stands()
    assert before[-2:] == (0, 0), "owed, or still owing the customer"
    for _ in range(2):
        run_charges(cast, later=timedelta(days=32))
        assert len(periods(cast, held)) == 1, "charged after the closing"
        assert stands() == before, "the run changed an amount after the closing"
