"""Prepaid runs out and renews: charging is switched on, the next period is due
with no money, nothing is owed, the service goes off once the customer was told
the full days before; money arrives and it comes back. The mail server is made
up, and only the runs are told it is later. The portal and the sign-in server
are walked in test_prepaid_top_up. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.models import ServiceInstance

from tests.scenarios.charging_pressed import (
    periods,
    prepaid_customer,
    stop_after_the_days,
    waiting_is_paid,
    warned_and_unpaid,
)
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FINANCE
from tests.scenarios.selling import PRICE, _pay
from tests.scenarios.service_of import make_service


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J35")
@pytest.mark.journey("J22")
def test_prepaid_runs_out_and_renews(
    cast: Cast, database: dict[str, str], reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"renews-{held.run[:8]}@example.com"
    price = Decimal(PRICE)
    desk = FINANCE | {"services.service.read"}
    with mail_server(cast, database, reaches="test") as mail:
        prepaid_customer(cast, held, key, address)
        service = make_service(cast, held, key)
        cast.run_job("services", "run_services")

        # warned, and the next period is due with no money
        warned_and_unpaid(cast, held, mail, address)
        cast.run_job("services", "run_services")
        with cast.staff("desk", desk) as ctx:
            row = ctx.db.get(ServiceInstance, service)
            assert "not_paid" not in (row.why_off or ""), "off before the full days"
        stop_after_the_days(cast, mail)
        cast.run_job("services", "run_services")
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -price, "booked twice"
        assert balance(ctx, held.ids["account:receivable"]) == 0, (
            "a prepaid customer owes nothing"
        )
    with cast.staff("desk", desk) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert "not_paid" in (row.why_off or ""), "still on without payment"

    # the money arrives
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:renew")
    waiting_is_paid(cast)
    cast.run_job("services", "run_services")
    _, second = periods(cast, held)
    assert second.invoice_id and second.state != "waiting", second
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -2 * price, (
            "the waiting period was not charged"
        )
        assert balance(ctx, held.ids["account:customer_credit"]) == 0
        assert balance(ctx, held.ids["account:receivable"]) == 0
    with cast.staff("desk", desk) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert "not_paid" not in (row.why_off or ""), "paid, and still off"
