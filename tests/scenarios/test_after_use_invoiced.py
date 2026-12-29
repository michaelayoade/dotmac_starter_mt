"""An account that pays after use is invoiced for what has no paid period of
its own: extra data, bought data and an order line, each by the invoice maker
the app composes. A charge kept as never to be invoiced is invoiced when asked
again. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import ChargeV1, RatedChargeKeyV1
from dotmac_money_flows.charging import ask_for_charges, charge_state
from dotmac_money_flows.waiting import WaitingCharge, WaitingStatus, retry
from dotmac_sales.billed import SOURCE_KIND
from dotmac_sales.models import Quote, SalesOrder, SalesOrderLine
from dotmac_sales.settings import ORDER_TAX_CATEGORY
from dotmac_services.models import ServiceInstance
from dotmac_usage_rating.charges import bought_charge, charge_of
from dotmac_usage_rating.contracts import CreateRatingRule, RateUsage
from dotmac_usage_rating.models import RatedUsageObligation, TopUpState, UsageTopUp
from dotmac_usage_rating.service import create_rating_rule, rate_usage
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, SALES, of
from tests.scenarios.selling import PRICE
from tests.scenarios.service_of import make_service


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _used(cast: Cast, held: Held, key: str) -> None:
    """Three gigabytes of extra use of ``held``'s service, rated."""
    now = datetime.now(UTC)
    with cast.staff("rating", frozenset({"usage_rating.price.write"})) as ctx:
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"w-{held.run[:8]}",
                "data",
                "GB",
                Decimal("1.00"),
                "NGN",
                now - timedelta(days=1),
            ),
        )
        rate_usage(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=RateUsage(
                f"{key}:use",
                held.ids["service"],
                rule.id,
                Decimal("3"),
                now,
                now,
            ),
        )


def _extra(ctx: ListContext) -> ChargeV1:
    row = ctx.db.scalars(select(RatedUsageObligation)).one()
    charge = charge_of(ctx.db, ctx.tenant_id, row)
    assert charge is not None, "nobody pays for the service"
    return charge


def _ready(cast: Cast, held: Held, key: str) -> None:
    invoiced(cast, held, key, "postpaid", service=True)
    make_service(cast, held, key)


def _invoiced(ctx: ListContext, charge: ChargeV1) -> None:
    answer = charge_state(ctx.db, ctx.tenant_id, charge.key)
    assert answer is not None and answer.state == "invoiced", answer
    assert answer.invoice_id is not None


def test_extra_data_is_invoiced_after_use(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _ready(cast, held, key)
    _used(cast, held, key)
    with cast.staff("desk", of(CHARGE)) as ctx:
        charge = _extra(ctx)
        ask_for_charges(ctx, [charge], Key("job", f"{key}:extra"))
    with cast.staff("desk", of(CHARGE)) as ctx:
        _invoiced(ctx, charge)


def test_bought_data_is_invoiced_after_use(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _ready(cast, held, key)
    now = datetime.now(UTC)
    with cast.staff("desk", of(CHARGE)) as ctx:
        service = ctx.db.get(ServiceInstance, UUID(held.ids["service"]))
        order = uuid4()
        # the row the "buy" action makes; the action itself is not walked here
        row = UsageTopUp(
            id=order,
            tenant_id=ctx.tenant_id,
            service_id=service.id,
            customer_id=service.customer_id,
            period_start=now.date().replace(day=1),
            bytes=5_000_000_000,
            source_ref=f"order:{order}",
            state=TopUpState.ordered,
            price=Decimal("20.00"),
            currency="NGN",
            ordered_at=now,
        )
        ctx.db.add(row)
        ctx.db.flush()
        charge = bought_charge(ctx.db, ctx.tenant_id, row)
        assert charge is not None, "nobody pays for the service"
        ask_for_charges(ctx, [charge], Key("job", f"{key}:bought"))
    with cast.staff("desk", of(CHARGE)) as ctx:
        _invoiced(ctx, charge)


@pytest.mark.journey("E13")
def test_an_order_line_is_invoiced_after_use(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid", service=True)
    rights = (
        SALES
        | of(CHARGE)
        | {"sales.order.change", "sales.order.confirm", "sales.order.charge"}
    )
    with cast.staff("sales", rights) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("sales"),
            ORDER_TAX_CATEGORY.key,
            "std",
            tenant_id=ctx.tenant_id,
        )
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={
                "lead_id": "",
                "customer_id": held.ids["customer"],
                "currency": "NGN",
            },
            lines={
                "quote_line": [
                    {"description": "A visit", "quantity": "1", "unit_price": PRICE}
                ]
            },
        )
    with cast.staff("sales", rights) as ctx:
        quote = UUID(held.ids["quote"])
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.staff("sales", rights) as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "in_person", "somebody_else": "false"},
        )
    with cast.staff("sales", rights) as ctx:
        sold = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        if sold.status == "waiting_payment":
            carry_out(
                ctx,
                SalesOrder,
                "confirm",
                sold.id,
                key=f"{key}:confirm",
                reason="pays after",
                values={"despite_coverage": ""},
            )
        held.ids["order"] = str(sold.id)
    with cast.staff("sales", rights) as ctx:
        carry_out(
            ctx, SalesOrder, "charge", UUID(held.ids["order"]), key=f"{key}:charge"
        )
    with cast.staff("sales", rights) as ctx:
        line = ctx.db.scalars(
            select(SalesOrderLine).where(
                SalesOrderLine.order_id == UUID(held.ids["order"])
            )
        ).one()
        billed = RatedChargeKeyV1("sales", SOURCE_KIND, str(line.id), "1")
        answer = charge_state(ctx.db, ctx.tenant_id, billed)
        assert answer is not None and answer.state == "invoiced", answer


def test_a_charge_kept_as_never_is_invoiced_when_asked_again(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _ready(cast, held, key)
    _used(cast, held, key)
    with cast.staff("desk", of(CHARGE)) as ctx:
        charge = _extra(ctx)
        # as an earlier version left it: refused for want of a period
        kept = WaitingCharge(
            tenant_id=ctx.tenant_id,
            billing_account_id=charge.billing_account_id,
            source_system=charge.key.source_system,
            source_kind=charge.key.source_kind,
            source_fact_id=charge.key.source_fact_id,
            source_fact_version=charge.key.source_fact_version,
            since=ctx.now,
            tried_at=ctx.now,
            reason="The charge has no period.",
            status=WaitingStatus.never,
        )
        ctx.db.add(kept)
        ctx.db.flush()
        held.ids["waiting"] = str(kept.id)
    with cast.staff("desk", of(CHARGE)) as ctx, job_run("money_flows:retry_charge"):
        retry(ctx.db, ctx.tenant_id, UUID(held.ids["waiting"]))
    with cast.staff("desk", of(CHARGE)) as ctx:
        _invoiced(ctx, charge)
