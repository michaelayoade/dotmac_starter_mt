"""A customer who has a service takes a second one: customer service puts the
plan on their account from today and starts it, the service and its login are
made, the network operator gives it a fixed address, the sign-in server is told,
and the money for both is received and charged by the run, with charging
switched on as a test installation may.

Adding a service this way makes no service order: no page makes one. The
sign-in server is a stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.charging_pressed import charge_services, periods, run_charges
from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import internet_service, login_of
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.selling import PRICE, _activate, _subscribe
from tests.scenarios.test_ip_addresses import OPERATOR, _range

#: Both services' first period.
BOTH = Decimal(PRICE) * 2


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J20")
@pytest.mark.journey("J24")
def test_a_customer_takes_a_second_service(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    first = internet_service(cast, held, key)
    first_subscription = held.ids["subscription"]
    for name in ("subscription", "service"):
        held.ids.pop(name, None)
        held.sent.pop(name, None)

    # the plan is chosen and starts today
    with cast.acting("desk", "agent") as ctx:
        _subscribe(ctx, held, f"{key}:second")
    with cast.acting("desk", "agent") as ctx:
        _activate(ctx, held, f"{key}:second:activate")
    cast.run_job("services", "run_services")

    with cast.acting(*OPERATOR) as ctx:
        service = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()
        assert service != first, "no second service"
        username = login_of(ctx, service).username
        assert username != login_of(ctx, first).username, "one login for both"
    # its address, from a range for customers
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:site",
            "site",
            "network_site",
            given={
                "code": f"s-{held.run[:8]}",
                "name": "Made-up mast",
                "site_kind": "pop",
            },
        )
    _range(cast, held, "v4", "198.51.100.0/28", "ipv4")
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            ServiceInstance,
            "give_address",
            service,
            key=f"{key}:address",
            values={"range": held.ids["v4"]},
        )
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        address = row.fixed_address
        assert address and address.startswith("198.51.100."), address
    cast.run_job("services", "run_services")
    run(cast, far)
    sent = far.logins(username)
    assert sent and on(sent[-1]), "the server isn't told of the new login"
    told = {(one["key"], one["value"]) for one in sent[-1]["attributes"]}
    assert ("framed_ipv4_address", address) in told, told

    # the money: both first periods are received, then charged by the run
    with cast.acting("accountant", "accountant") as ctx:
        account = ctx.db.scalars(
            select(BillingAccount.id).where(
                BillingAccount.tenant_id == ctx.tenant_id,
                BillingAccount.customer_id == UUID(held.ids["customer"]),
            )
        ).one()
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            account,
            key=f"{key}:paid",
            values={
                "amount": str(BOTH),
                "paid_on": datetime.now(UTC).date().isoformat(),
                "reference": f"PAY-{held.run[:10]}",
                "paid_into": "not known",
            },
        )
    charge_services(cast, held, key)

    def stands() -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Cash, unused credit, earned, owed."""
        with cast.acting("accountant", "accountant") as ctx:
            return (
                balance(ctx, held.ids["account:cash"]),
                -balance(ctx, held.ids["account:customer_credit"]),
                -balance(ctx, held.ids["account:revenue"]),
                balance(ctx, held.ids["account:receivable"]),
            )

    def invoices() -> list[UUID]:
        """One period charged for each of the two services, each invoiced."""
        found = []
        for subscription in (first_subscription, held.ids["subscription"]):
            of_one = Held()
            of_one.ids["subscription"] = subscription
            [period] = periods(cast, of_one)
            assert period.invoice_id, period
            found.append(period.invoice_id)
        return found

    run_charges(cast)
    assert stands() == (BOTH, 0, BOTH, 0)
    made = invoices()
    assert made[0] != made[1], "one invoice for both"
    run_charges(cast)
    assert stands() == (BOTH, 0, BOTH, 0), "a period was charged twice"
    assert invoices() == made
