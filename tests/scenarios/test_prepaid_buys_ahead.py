"""A prepaid customer with money on their account pays for the next period from
their portal: the money is held, the renewal takes it and the service stays on.
Charging is switched on, the charge is the run's, and both switches start off and
are switched on inside the walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing.contracts import AcceptSettlementV1, SettlementFundingLane
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.outside_switches import LISTS_DOMAIN
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions.models import SubscriptionContract, SubscriptionNextPeriod
from sqlalchemy import select

from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges, waiting_is_paid
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press
from tests.scenarios.roles import FINANCE, SETUP
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE, billing, money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J22")
def test_the_next_period_is_bought_before_the_end(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    with cast.staff("setup", SETUP) as ctx:
        open_ahead(ctx, held, 33, f"{key}:ahead")
    contract = UUID(held.ids["subscription"])
    account = UUID(held.ids["account_of_customer"])
    subscription = kind_of(SubscriptionContract.__table__)
    assert subscription is not None

    def next_periods() -> list[str]:
        with cast.staff("finance", FINANCE) as ctx:
            return list(
                ctx.db.scalars(
                    select(SubscriptionNextPeriod.state).where(
                        SubscriptionNextPeriod.contract_id == contract
                    )
                )
            )

    def stands(revenue: Decimal, credit: Decimal | None = None) -> None:
        with cast.staff("finance", FINANCE) as ctx:
            assert balance(ctx, held.ids["account:revenue"]) == revenue
            if credit is not None:
                assert balance(ctx, held.ids["account:customer_credit"]) == credit
            assert balance(ctx, held.ids["account:receivable"]) == 0, (
                "a prepaid customer owes nothing"
            )

    # money for one more period is already on the account
    with cast.staff("finance", FINANCE) as ctx:
        billing(
            ctx,
            "billing.payment.receive",
            AcceptSettlementV1(
                scope=TenantScope(ctx.tenant_id),
                billing_account_id=account,
                source_system="integrator",
                source_settlement_key=f"walk:{uuid4().hex}",
                source_version="1",
                amount=money(),
                occurred_at=ctx.now,
                observed_at=ctx.now,
                confirmation_evidence="provider_settled",
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            ),
            f"{key}:ahead",
        )
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
    with cast.staff("setup", SETUP) as ctx:
        for domain, setting in (
            (SettingDomain("subscriptions"), "prepaid.buy_ahead"),
            (
                LISTS_DOMAIN,
                "outside_" + subscription.audience_right(CUSTOMER, "buy_next_period"),
            ),
        ):
            upsert_by_key(ctx.db, domain, setting, "true", tenant_id=ctx.tenant_id)

    stands(-Decimal(PRICE), -Decimal(PRICE))

    # the customer reads the price and pays ahead, in their portal
    with cast.outside("customer", party) as ctx:
        pressed = press(ctx, subscription.code, contract, "buy_next_period")
        assert pressed.status_code == 303, bytes(pressed.body).decode()
    assert next_periods() == ["held"], next_periods()
    stands(-Decimal(PRICE))

    # the renewal takes the held money, nothing waits and the service stays on
    run_charges(cast, later=timedelta(days=32))
    _, second = periods(cast, held)
    assert second.invoice_id, f"money was held and the period still waits: {second}"
    stands(-2 * Decimal(PRICE), Decimal(0))
    run_charges(cast, later=timedelta(days=32))
    waiting_is_paid(cast)
    stands(-2 * Decimal(PRICE), Decimal(0))
    cast.run_job("services", "run_services")
    with cast.staff("desk", FINANCE | {"services.service.read"}) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert "not_paid" not in (row.why_off or ""), "paid ahead, and off"
