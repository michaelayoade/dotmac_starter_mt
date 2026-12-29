"""On a filled database, for one paid prepaid service: a lower price, a planned
end taken back, and a voided period that is not billed again. Every period is
charged by the run with charging switched on. Written, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_subscriptions.charges import _row_key, answer_voided, line_state
from dotmac_subscriptions.contract_end import end_on_day, take_back_end
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    PriceChange,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.pages import _publish
from dotmac_subscriptions.price_changes import Terms, apply_contract, moves, save
from sqlalchemy import func, select

from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges, waiting_is_paid
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    BOOKKEEPING,
    CREDIT,
    END,
    FINANCE,
    PRICE_PLAN,
    of,
)
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _pay


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _paid_month(cast: Cast, held: Held) -> str:
    """A month paid and charged, and the books open 40 days on: the walks' key."""
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    with cast.staff("books", of(BOOKKEEPING)) as ctx:
        open_ahead(ctx, held, 40, f"{key}:ahead")
    return key


def _books(cast: Cast, held: Held) -> tuple:
    with cast.staff("finance", FINANCE) as ctx:
        return tuple(
            balance(ctx, held.ids[f"account:{name}"])
            for name in ("cash", "revenue", "customer_credit", "receivable")
        )


def _money_whole(cast: Cast) -> None:
    with cast.staff("finance", FINANCE) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 6, 7, 9, 12})


def _next_month_is_charged(cast: Cast, held: Held, key: str, price: str) -> None:
    """``price`` paid, and the run 40 days on, twice: the next period's own
    invoice is of ``price``, and by hand 100.00 and ``price`` are in and earned."""
    held.ids["pay_amount"] = price
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:next")
    waiting_is_paid(cast)
    both = Decimal("100.00") + Decimal(price)
    for _ in range(2):
        run_charges(cast, later=timedelta(days=40))
        _, second = periods(cast, held)
        assert second.invoice_id, f"the next period has no invoice: {second}"
        with cast.staff("finance", FINANCE) as ctx:
            paper = ctx.db.scalars(
                select(BillingDocument).where(BillingDocument.id == second.invoice_id)
            ).one()
            assert paper.grand_total == Decimal(price), paper.grand_total
        assert _books(cast, held) == (both, -both, 0, 0)


def _service(ctx: ListContext, held: Held) -> SubscriptionContract:
    return ctx.db.get(SubscriptionContract, UUID(held.ids["subscription"]))


def _rows(ctx: ListContext, contract_id: UUID) -> list[SubscriptionLineCharge]:
    return list(
        ctx.db.scalars(
            select(SubscriptionLineCharge)
            .where(SubscriptionLineCharge.contract_id == contract_id)
            .order_by(SubscriptionLineCharge.number)
        )
    )


def _price(ctx: ListContext, contract_id: UUID) -> Decimal:
    return ctx.db.scalar(
        select(SubscriptionContractLine.unit_price)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(SubscriptionContractVersion.contract_id == contract_id)
        .order_by(SubscriptionContractVersion.version.desc())
        .limit(1)
    )


@pytest.mark.journey("J40")
def test_a_lower_price_starts_after_what_was_already_asked(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = _paid_month(cast, held)
    with cast.staff("pricing", of(PRICE_PLAN)) as ctx:
        service = _service(ctx, held)
        plan = ctx.db.get(Offer, UUID(held.ids["plan"]))
        today = ctx.now.date()
        values = {
            "price_is": "catalog_price",
            "amount": "90.00",
            "currency": "NGN",
            "on_sale_from": today.isoformat(),
        }
        _publish(ctx, plan.id, plan.code, plan.name, 2, values)
        terms = Terms(Decimal("90.00"), "NGN", 2, (None,) * 4, "", today)
        found = moves(ctx.db, ctx.tenant_id, plan, terms, ctx.now, lock=True)
        assert [move.why for move in found] == [""]
        save(ctx.db, ctx.tenant_id, plan, _newest(ctx, plan.id), found, terms)
        row = ctx.db.scalars(
            select(PriceChange).where(PriceChange.contract_id == service.id)
        ).one()
        assert row.said_day is not None  # a lower price is told too
        assert apply_contract(ctx.db, ctx.tenant_id, service.id, ctx.now) == 0
    before = _books(cast, held)
    run_charges(cast)  # the same day: what was asked stays as asked
    assert len(periods(cast, held)) == 1
    assert _books(cast, held) == before
    _next_month_is_charged(cast, held, key, "90.00")
    with cast.staff("pricing", of(PRICE_PLAN)) as ctx:
        assert _price(ctx, UUID(held.ids["subscription"])) == Decimal("90.00")
    _money_whole(cast)


def _newest(ctx: ListContext, plan_id: UUID):
    return ctx.db.scalars(
        select(OfferVersion)
        .where(OfferVersion.offer_id == plan_id)
        .order_by(OfferVersion.version.desc())
        .limit(1)
    ).one()


@pytest.mark.journey("J40")
def test_a_planned_end_taken_back_leaves_the_service_running(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = _paid_month(cast, held)
    with cast.staff("end", of(END)) as ctx:
        service = _service(ctx, held)
        # before the next month begins: with the end still planned it is not asked
        day = ctx.now.date() + timedelta(days=10)
        mark = Key("message", f"{key}:notice")
        assert not end_on_day(ctx, [service.id], day, reason="notice", key=mark)
        assert service.planned_step == "end"
        assert not take_back_end(ctx, reason="withdrawn", key=mark)
        ctx.db.refresh(service)
        assert service.planned_step is None and str(service.status) == "active"
    _next_month_is_charged(cast, held, key, "100.00")
    _money_whole(cast)


@pytest.mark.journey("J40")
@pytest.mark.parametrize("again", [False, True], ids=["not again", "again"])
def test_a_voided_period_is_billed_as_answered(
    cast: Cast, reaches_nobody: None, again: bool
) -> None:
    held = Held()
    _paid_month(cast, held)
    with cast.staff("finance", of(CREDIT)) as ctx:
        service = _service(ctx, held)
        (row,) = _rows(ctx, service.id)
        old = _row_key(row)
        state = line_state(ctx.db, ctx.tenant_id, row)
        assert state is not None and state.invoice_id is not None
        assert answer_voided(ctx.db, ctx.tenant_id, old, again, None, "wrong")
    before = _books(cast, held)
    assert before[-1] == 0, "a prepaid customer has a debt"
    for _ in range(2):  # once, however often the run goes
        run_charges(cast)
        with cast.staff("finance", of(CREDIT)) as ctx:
            (row,) = _rows(ctx, UUID(held.ids["subscription"]))
            rows = ctx.db.scalar(
                select(func.count())
                .select_from(SubscriptionLineCharge)
                .where(
                    SubscriptionLineCharge.contract_id == row.contract_id,
                    SubscriptionLineCharge.number == row.number,
                )
            )
            assert rows == 1 and not row.ask_again
            assert (row.free, row.again) == ((False, 1) if again else (True, 0))
            if again:  # asked once more, and it waits: no money is on the account
                asked = line_state(ctx.db, ctx.tenant_id, row)
                assert asked is not None and asked.state == "waiting", asked
        assert _books(cast, held) == before, "the run changed an amount"
    _money_whole(cast)
