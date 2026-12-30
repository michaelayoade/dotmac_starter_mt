"""Paying ahead on the database: a record that no longer fits gives its money back
before the charge is asked (F5), and no money of another customer's account is set
aside (F6). Written, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import dotmac_subscriptions.next_period as next_period
import pytest
from dotmac_billing.contracts import AcceptSettlementV1, SettlementFundingLane
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import hold_next_period
from dotmac_subscriptions.charges import charge_account
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionNextPeriod,
)
from dotmac_subscriptions.settings import BUY_AHEAD

from tests.scenarios.books import open_ahead
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHARGE, FINANCE, SETUP, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE, billing, money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _ready(cast: Cast, monkeypatch) -> Held:
    """A running prepaid service, money for one more period on the account,
    paying ahead switched on."""
    held = Held()
    paying_customer(cast, held, f"walk:{held.run}")
    with cast.staff("setup", SETUP) as ctx:
        open_ahead(ctx, held, 32, f"walk:{held.run}:ahead")
    monkeypatch.setattr(
        next_period,
        "charging_since",
        stand_in(next_period.charging_since, lambda *a: date(2000, 1, 1)),
    )
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db,
            BUY_AHEAD.domain,
            BUY_AHEAD.key,
            True,
            tenant_id=ctx.tenant_id,
        )
        billing(
            ctx,
            "billing.payment.receive",
            AcceptSettlementV1(
                scope=TenantScope(ctx.tenant_id),
                billing_account_id=UUID(held.ids["account_of_customer"]),
                source_system="integrator",
                source_settlement_key=f"walk:{uuid4().hex}",
                source_version="1",
                amount=money(),
                occurred_at=ctx.now,
                observed_at=ctx.now,
                confirmation_evidence="provider_settled",
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            ),
            f"walk:{held.run}:ahead",
        )
    return held


def _set_aside(ctx: ListContext, held: Held) -> SubscriptionNextPeriod:
    contract = ctx.db.get(SubscriptionContract, UUID(held.ids["subscription"]))
    said = next_period.quote(ctx.db, contract, ctx.now)
    offer_id = next_period.offer_of(ctx.db, said.line)
    row = SubscriptionNextPeriod(
        tenant_id=ctx.tenant_id,
        contract_id=contract.id,
        line_key=said.line.contract_line_key,
        billing_account_id=contract.billing_account_id,
        number=said.number,
        offer_id=offer_id,
        quantity=said.line.quantity,
        unit_price=said.line.unit_price,
        price=said.price.amount,
        total=said.total.amount,
        currency=said.total.currency.code,
        state="waiting",
        asked_at=ctx.now,
    )
    ctx.db.add(row)
    ctx.db.flush()
    hold_id = hold_next_period(
        ctx.db,
        TenantScope(ctx.tenant_id),
        next_period._owed(row),
        key=f"next-period:{row.id}:hold",
        at=ctx.now,
        right="subscriptions.subscription.cancel",
    )
    next_period.OWNER.held(ctx.db, ctx.tenant_id, row.id, hold_id)
    return row


def test_a_record_that_no_longer_fits_pays_the_charge_from_its_money(
    cast: Cast, monkeypatch
) -> None:
    held = _ready(cast, monkeypatch)
    with cast.staff("finance", FINANCE | of(CHARGE)) as ctx:
        row = _set_aside(ctx, held)
        row.quantity += 1  # the plan or quantity changed since the press
        ctx.db.flush()
        record = row.id
    with cast.staff("billing run", of(CHARGE)) as ctx:
        report = charge_account(
            ctx,
            UUID(held.ids["account_of_customer"]),
            ctx.now + timedelta(days=32),
            date(2000, 1, 1),
        )
        assert not report.waiting, "the money stayed held while the charge waited"
    with cast.staff("finance", FINANCE) as ctx:
        assert ctx.db.get(SubscriptionNextPeriod, record).state == "given_back"
        assert balance(ctx, held.ids["account:revenue"]) == -2 * Decimal(PRICE)
        assert balance(ctx, held.ids["account:customer_credit"]) == 0


def test_another_customers_account_is_not_set_aside_from(
    cast: Cast, monkeypatch
) -> None:
    held = _ready(cast, monkeypatch)
    with cast.staff("finance", FINANCE | of(CHARGE)) as ctx:
        contract = ctx.db.get(SubscriptionContract, UUID(held.ids["subscription"]))
        contract.customer_id = uuid4()  # the account is not this customer's
        with pytest.raises(next_period.NotOffered):
            next_period.quote(ctx.db, contract, ctx.now)
        ctx.db.rollback()
