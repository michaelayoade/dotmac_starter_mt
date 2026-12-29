"""A customer changes plan in the month they paid for: to a dearer one (asked,
agreed, the difference paid, carried out) and to a cheaper one (carried out,
the days left credited).

Staff ask on the customer's word. The periods are charged by the run with
charging switched on. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing.contracts import AcceptSettlementV1, SettlementFundingLane
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.settings import AT_ONCE, STARTS
from dotmac_subscriptions.models import SubscriptionPlanChange
from sqlalchemy import select

from tests.scenarios.charging_pressed import run_charges, waiting_is_paid
from tests.scenarios.equipment import StandIn, login_for, run, sends_to
from tests.scenarios.journey import Held, Missing, carry_out, gap, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHANGES, FINANCE, PRICE_PLAN, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import billing, money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _changes_start_at_once(cast: Cast) -> None:
    """The company's choice: without it an agreed change waits for the end of
    the paid period (the default)."""
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db, STARTS.domain, STARTS.key, AT_ONCE, tenant_id=cast.organisation
        )


@pytest.mark.journey("J8")
def test_a_plan_is_changed_and_the_difference_paid(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    before = far.logins(name)[-1]["attributes"]
    code = f"big-{held.run[:8]}"
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        make(
            ctx,
            held,
            f"{key}:bigger",
            "bigger",
            "plan",
            given={
                "name": "Made-up bigger plan",
                "code": code,
                "price_is": "catalog_price",
                "amount": "200.00",
                "down_kbps": "40000",
                "up_kbps": "20000",
                "currency": "NGN",
                "on_sale_from": ctx.now.date().isoformat(),
            },
        )
    _changes_start_at_once(cast)
    with cast.staff("desk", CHANGES) as ctx:
        make(
            ctx,
            held,
            f"{key}:change",
            "change",
            "change_request",
            given={
                "customer_id": held.ids["customer"],
                "service_said": str(service),
                "requested_offer_reference": code,
                "new_address": "",
                "served_site": "",
            },
        )
    change = UUID(held.ids["change"])

    def press(action: str, **values: str) -> None:
        with cast.staff("desk", CHANGES) as ctx:
            carry_out(
                ctx,
                ServiceChangeRequest,
                action,
                change,
                key=f"{key}:{action}",
                values=values,
            )

    with cast.staff("desk", CHANGES) as ctx:
        said = ctx.db.get(ServiceChangeRequest, change).price_said
        assert said, "no price is shown to agree to"
    press("confirm", agreed=said)
    # nobody presses "apply": an agreed change is carried out by itself
    cast.run_job("service_changes", "carry_changes")

    # more money for time already paid: nothing changes until it is in
    with cast.staff("desk", CHANGES) as ctx:
        waiting = ctx.db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == ctx.tenant_id
            )
        ).one()
        assert waiting.state == "waiting", "changed unpaid"
        # by hand: changed on the day the paid period started, so the whole
        # difference of the two prices: 200.00 - 100.00
        assert waiting.due_now == Decimal("100.00"), waiting.due_now
    run(cast, far)
    assert far.logins(name)[-1]["attributes"] == before, "faster before paid"
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:cash"]) == Decimal("100.00")
    with cast.staff("finance", FINANCE) as ctx:
        billing(
            ctx,
            "billing.payment.receive",
            AcceptSettlementV1(
                scope=TenantScope(ctx.tenant_id),
                billing_account_id=UUID(held.ids["account_of_customer"]),
                source_system="integrator",
                source_settlement_key=f"walk:{uuid4().hex}",
                source_version="1",
                amount=money("200.00"),
                occurred_at=ctx.now,
                observed_at=ctx.now,
                confirmation_evidence="provider_settled",
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            ),
            f"{key}:difference",
        )
    waiting_is_paid(cast)
    cast.run_job("subscriptions", "settle_upgrades")
    cast.run_job("service_changes", "carry_changes")

    with cast.staff("desk", CHANGES) as ctx:
        done = ctx.db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == ctx.tenant_id
            )
        ).one()
        assert done.state == "applied", "paid, and the plan did not change"
        row = ctx.db.get(ServiceChangeRequest, change)
        assert str(getattr(row.status, "value", row.status)) == "applied"
    # by hand: 100.00 + 200.00 received; 100.00 + 100.00 charged; 100.00 kept
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:cash"]) == Decimal("300.00")
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal("200.00")
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal("100.00")
        assert balance(ctx, held.ids["account:receivable"]) == 0
    run_charges(cast)  # the same day again: nothing more is asked
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal("200.00")
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal("100.00")
        assert balance(ctx, held.ids["account:receivable"]) == 0
    cast.run_job("services", "run_services")
    run(cast, far)
    assert far.logins(name)[-1]["attributes"] != before, "paid, at the old speed"
    raise Missing(
        "a change of plan, not fully played:\n"
        + "\n".join(
            (gap("service changes", "the customer asking and agreeing in the portal"),)
        )
    )


@pytest.mark.journey("J8")
def test_a_cheaper_plan_credits_the_days_left(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    code = f"small-{held.run[:8]}"
    with cast.acting("plans", "commercial_manager") as ctx:
        # the plan they are on credits the days left, as whoever sells it says
        item = kind("plan")
        current = held.ids["plan"]
        seen = item.kind.declared.spec.version.read(ctx, current)
        said = {"downgrade_gives_back": "true"}
        save(ctx, item, current, said, {}, seen, key=f"{key}:gives-back")
        make(
            ctx,
            held,
            f"{key}:smaller",
            "smaller",
            "plan",
            given={
                "name": "Made-up smaller plan",
                "code": code,
                "price_is": "catalog_price",
                "amount": "50.00",
                "down_kbps": "10000",
                "up_kbps": "5000",
                "currency": "NGN",
                "on_sale_from": ctx.now.date().isoformat(),
            },
        )
    _changes_start_at_once(cast)
    with cast.acting("supervisor", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"{key}:change",
            "change",
            "change_request",
            given={
                "customer_id": held.ids["customer"],
                "service_said": str(service),
                "requested_offer_reference": code,
                "new_address": "",
                "served_site": "",
            },
        )
    change = UUID(held.ids["change"])
    with cast.acting("supervisor", "supervisor") as ctx:
        price = ctx.db.get(ServiceChangeRequest, change).price_said
        assert price, "no price is shown to agree to"
        carry_out(
            ctx,
            ServiceChangeRequest,
            "confirm",
            change,
            key=f"{key}:confirm",
            values={"agreed": price},
        )
    cast.run_job("service_changes", "carry_changes")
    run_charges(cast)

    with cast.staff("finance", FINANCE) as ctx:
        done = ctx.db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == ctx.tenant_id
            )
        ).one()
        assert done.state == "applied", "the plan did not change"
        assert done.booked and done.credited, "the days left were not credited"
        # by hand: changed on the day the paid period started, so the whole
        # difference of the two prices: 100.00 - 50.00
        assert balance(ctx, held.ids["account:cash"]) == Decimal("100.00")
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal("50.00")
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal("50.00")
        assert balance(ctx, held.ids["account:receivable"]) == 0
    run_charges(cast)  # the same day again: nothing changes
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal("50.00")
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal("50.00")
        assert balance(ctx, held.ids["account:receivable"]) == 0
