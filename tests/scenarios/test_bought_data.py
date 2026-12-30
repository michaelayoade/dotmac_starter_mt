"""A prepaid customer buys data on the portal, and the same page is sent twice:
one order, one invoice paid out of their money, and the invoice's line names the
order (D-2453). Without the money it waits and is never a debt; a run broken off
leaves nothing. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_billing.models import BillingDocument, RatedObligation
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import NO_LINE_VERSION, charge_state, no_line_ref
from dotmac_usage_rating import jobs, settings
from dotmac_usage_rating.charges import bought_key
from dotmac_usage_rating.contracts import CreateRatingRule
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    TopUpState,
    UsageAllowance,
    UsageTopUp,
)
from dotmac_usage_rating.service import create_rating_rule
from sqlalchemy import func, select

from tests.scenarios.charging_pressed import waiting_is_paid
from tests.scenarios.journey import Held, broken_off, kind
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press
from tests.scenarios.roles import CHARGE, FINANCE, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _pay

_PRICE = Decimal("1000.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _data_is_on_sale(cast: Cast, held: Held, service: UUID) -> UUID:
    """The service's allowance, with 1,000.00 a gigabyte: the rows its plan's run
    writes."""
    first = datetime.now(UTC).date().replace(day=1)
    allowance = uuid4()
    with cast.staff("rating", of(CHARGE) | {"usage_rating.price.write"}) as ctx:
        for spec, value in (
            (settings.CHARGE_USAGE, "true"),
            (settings.CHARGE_FROM, first.isoformat()),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"b-{held.run[:8]}",
                "data",
                "GB",
                _PRICE,
                "NGN",
                datetime.now(UTC) - timedelta(days=1),
            ),
        )
        ctx.db.add(
            UsageAllowance(
                id=allowance,
                tenant_id=ctx.tenant_id,
                service_id=service,
                customer_id=UUID(held.ids["customer"]),
                included_bytes=0,
                rule_id=rule.id,
                effective_from=first,
                origin=AllowanceOrigin.plan,
                price_per_gigabyte=_PRICE,
                currency="NGN",
            )
        )
    return allowance


@pytest.mark.journey("J36")
def test_data_bought_on_the_portal_is_invoiced_once(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    with cast.staff("finance", FINANCE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        before = ctx.db.scalar(select(func.count()).select_from(BillingDocument))
    allowance = _data_is_on_sale(cast, held, service)

    for _ in range(2):  # the same page, sent twice
        with cast.outside("customer", party) as ctx:
            done = press(
                ctx,
                kind("usage_allowance").code,
                allowance,
                "buy_data",
                token="one-page",
                set_gigabytes="2",
            )
        assert done.status_code in (200, 303), bytes(done.body).decode()

    def run() -> None:
        ran = cast.run_job("usage_rating", "settle_orders")
        assert not ran.counters["failed"], ran.detail

    # no money: it waits, with no invoice and no debt
    with broken_off(jobs, "ask_for_charges", lambda args, kwargs: True):
        run()
    with cast.staff("finance", FINANCE) as ctx:
        order = ctx.db.scalars(select(UsageTopUp)).one()
        assert order.state == TopUpState.ordered, "usable, and not paid"
        waits = charge_state(ctx.db, ctx.tenant_id, bought_key(order.id))
        assert waits is not None and waits.state == "waiting", waits
        assert balance(ctx, held.ids["account:receivable"]) == 0, "a prepaid debt"
        papers = ctx.db.scalar(select(func.count()).select_from(BillingDocument))
        assert papers == before, "invoiced before it was paid"

    held.ids["pay_amount"] = "2000.00"
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:data-money")
    waiting_is_paid(cast)

    for _ in range(2):  # the run after the first asks nothing more
        run()
        with cast.staff("finance", FINANCE) as ctx:
            order = ctx.db.scalars(select(UsageTopUp)).one()
            assert (order.state, order.price) == (TopUpState.usable, 2 * _PRICE)
            asked = bought_key(order.id)
            answer = charge_state(ctx.db, ctx.tenant_id, asked)
            assert answer is not None and answer.state == "paid", answer
            paper = ctx.db.get(BillingDocument, answer.invoice_id)
            assert paper.grand_total == Decimal("2000.00"), paper.grand_total
            papers = ctx.db.scalar(select(func.count()).select_from(BillingDocument))
            assert papers == before + 1, "not one invoice more"
            line = ctx.db.scalars(
                select(RatedObligation).where(
                    RatedObligation.source_fact_id == str(order.id)
                )
            ).one()
            assert line.contract_line_ref == no_line_ref(asked)
            assert line.contract_version == NO_LINE_VERSION
            assert balance(ctx, held.ids["account:customer_credit"]) == 0
            assert balance(ctx, held.ids["account:receivable"]) == 0
