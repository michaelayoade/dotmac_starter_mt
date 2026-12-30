"""A customer pauses their own service in the portal and resumes it; then the
company pauses one they asked for by phone, which the customer cannot lift.

The service is shut and opened again at the sign-in server, which is a stand-in.
Nothing is charged or owed by pausing: the books stay as they were, and the
next month is charged once, by the run with charging switched on. The setup
of the customer and plan is the same as in the leaving walk. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.doctype_resource import loaded_kinds
from dotmac_kernel.outside_switches import customer_switches
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.events import subscription_status
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions.models import SubscriptionContract
from sqlalchemy import select

from tests.scenarios.books import open_ahead, open_books
from tests.scenarios.charging_pressed import (
    charged_by_run,
    periods,
    run_charges,
    waiting_is_paid,
)
from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import _internet_plan, login_of
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, balance, pressable
from tests.scenarios.portal_person import press
from tests.scenarios.relaying import relay
from tests.scenarios.roles import FINANCE, FRONT, SERVICE_DESK, SETUP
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
from tests.scenarios.test_ip_addresses import OPERATOR

DESK = ("desk", "agent")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J8")
def test_a_service_is_paused_and_resumed(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _internet_plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP | {"subscriptions.plan_family.write"}) as ctx:
            step(ctx, held, f"{key}:{name}")
    email = f"pauser-{held.run[:8]}@example.com"
    company_and_area(cast, held, f"{key}:company")
    with cast.staff("setup", SETUP) as ctx:
        # the next month is charged 32 days ahead
        open_ahead(ctx, held, 33, f"{key}:ahead")
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Pauser {held.run[:8]}",
            email=email,
            area=held.ids["area"],
        )
        held.ids["customer"], party = str(opened.account.id), opened.account.party_id
        portal_auth.give_access(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience="customer",
            party_id=party,
            email=email,
        )
    for name, step in (
        ("account", _account),
        ("subscribe", _subscribe),
        ("activate", _activate),
    ):
        with cast.staff("front", FRONT) as ctx:
            step(ctx, held, f"{key}:{name}")
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    subscription = UUID(held.ids["subscription"])
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        service = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == subscription,
            )
        ).one()
        held.ids["service"] = str(service)
        act(
            ctx,
            held,
            f"{key}:installed",
            "service",
            "service",
            "installed",
            values={"device": f"CPE{held.run[:8]}".upper(), "why": "Fitted"},
        )
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    with cast.acting(*OPERATOR) as ctx:
        username = login_of(ctx, service).username
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:pay")
    charged_by_run(cast, held, key)

    def books() -> tuple:
        with cast.staff("finance", FINANCE) as ctx:
            return tuple(
                balance(ctx, held.ids[f"account:{name}"])
                for name in ("receivable", "customer_credit", "revenue")
            )

    def served() -> bool:
        cast.run_job("services", "run_services")
        run(cast, far)
        said = far.logins(username)
        assert said, "the server was never told"
        return on(said[-1])

    def status(ctx) -> str:  # type: ignore[no-untyped-def]
        row = ctx.db.get(SubscriptionContract, subscription, populate_existing=True)
        return str(row.status)

    assert served(), "not on before the pause"
    before = books()
    assert before[0] == 0, "a prepaid customer has a debt"
    code = SubscriptionContract.__kind__.code
    until = (datetime.now(UTC).date() + timedelta(days=7)).isoformat()

    # the company has not said customers may pause: no button
    with cast.outside("customer", party) as ctx:
        assert "pause" not in pressable(ctx, "subscription", subscription)
    spec = next(
        spec
        for spec, rights in customer_switches(tuple(loaded_kinds()))
        if spec.label == "Customers pause their own service"
    )
    cast.switch_on(spec)

    # longer than the company allows is refused, and nothing moves
    too_long = (datetime.now(UTC).date() + timedelta(days=400)).isoformat()
    with cast.outside("customer", party) as ctx:
        refused = press(
            ctx,
            code,
            subscription,
            "pause",
            set_paused_until=too_long,
            reason="Away",
        )
        assert refused.status_code != 303, "a year's pause was taken"
        assert "A pause lasts from" in bytes(refused.body).decode()
    with cast.outside("customer", party) as ctx:
        pressed = press(
            ctx, code, subscription, "pause", set_paused_until=until, reason="Away"
        )
        assert pressed.status_code == 303, bytes(pressed.body).decode()
    with cast.outside("customer", party) as ctx:
        assert status(ctx) == "paused"
        assert "resume" in pressable(ctx, "subscription", subscription)
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    assert not served(), "the paused service still answers"
    assert books() == before, "pausing moved money"

    with cast.outside("customer", party) as ctx:
        pressed = press(ctx, code, subscription, "resume")
        assert pressed.status_code == 303, bytes(pressed.body).decode()
    with cast.outside("customer", party) as ctx:
        assert status(ctx) == "active"
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    assert served(), "not back after resuming"

    # by phone: customer service has no such button, the network operator does
    with cast.acting(*DESK) as ctx:
        assert "pause" not in pressable(ctx, "service", service)
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            ServiceInstance,
            "pause",
            service,
            key=f"{key}:asked",
            values={"why": "Asked by phone", "until": until},
        )
    assert not served(), "paused on request, still on"
    with cast.outside("customer", party) as ctx:
        assert "resume" not in pressable(ctx, "subscription", subscription)
    with cast.acting(*OPERATOR) as ctx:
        carry_out(ctx, ServiceInstance, "resume", service, key=f"{key}:back")
    assert served(), "not back after the company resumed it"
    assert books() == before, "pausing on request moved money"

    # by hand: the next month takes the 100.00 paid for it, and only once
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:next")
    waiting_is_paid(cast)
    for _ in range(2):
        run_charges(cast, later=timedelta(days=32))
        _, second = periods(cast, held)
        assert second.invoice_id, f"the next month has no invoice: {second}"
        assert books() == (0, 0, -2 * Decimal(PRICE))
