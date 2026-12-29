"""A period paid ahead that costs more on its day (D-755, D-938). Written, never run.

The road: a prepaid customer pays, presses "Pay for the next period" (107.50 is
set aside), the VAT rate goes from 7.5% to 10% and the period comes due at 110.00.

What must stand in the tables:
- D-755: the charge WAITS (a pending funded charge, no second invoice); the
  record paid ahead stays "held" with its 107.50; adding 2.50 pays the charge,
  the record is "used" and nothing is left unused;
- D-938: what the waiting charge still takes is 2.50, not 110.00;
- two presses at once set the money aside once.

Modules: subscriptions, billing, money flows, tax, accounting. Off by default and
switched on in the case: the setting `prepaid.buy_ahead`. Stand-ins: the payment
provider (the confirmation is made up) and the day charging starts.

Not proven here: the message the customer gets, and the "will stop" message of a
second service that reads the figure of D-938.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import dotmac_subscriptions.next_period as next_period
import pytest
from dotmac_billing.contracts import AcceptSettlementV1, SettlementFundingLane
from dotmac_billing.models import BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows.funded_charge import key_for_charge_ref, waiting_amount
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_subscriptions.charges import charge_account
from dotmac_subscriptions.models import SubscriptionContract, SubscriptionNextPeriod
from dotmac_subscriptions.settings import BUY_AHEAD
from dotmac_tax.forms import publish_rule
from sqlalchemy import func, select

from tests.database_cases.shared import Press, at_once, needs
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHARGE, FINANCE, SETUP, of
from tests.scenarios.selling import billing, money

BUYER = frozenset(
    {
        "subscriptions.subscription.read",
        "subscriptions.subscription.buy_ahead",
        "billing.account.read",
    }
)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("subscriptions", "billing", "money_flows", "tax", "accounting")


def _add_money(cast: Cast, held: Held, amount: str, name: str) -> None:
    with cast.staff("finance", FINANCE) as ctx:
        billing(
            ctx,
            "billing.payment.receive",
            AcceptSettlementV1(
                scope=TenantScope(ctx.tenant_id),
                billing_account_id=UUID(held.ids["account_of_customer"]),
                source_system="integrator",
                source_settlement_key=f"case:{held.run}:{name}",
                source_version="1",
                amount=money(amount),
                occurred_at=ctx.now,
                observed_at=ctx.now,
                confirmation_evidence="provider_settled",
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            ),
            f"case:{held.run}:{name}",
        )


def _ready(cast: Cast, monkeypatch: pytest.MonkeyPatch) -> Held:
    """A running prepaid service at 107.50 a period, the same again unused on the
    account, paying ahead switched on."""
    held = Held()
    invoiced(cast, held, f"case:{held.run}", "prepaid")
    monkeypatch.setattr(
        next_period,
        "charging_since",
        stand_in(next_period.charging_since, lambda *a: date(2000, 1, 1)),
    )
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db, BUY_AHEAD.domain, BUY_AHEAD.key, True, tenant_id=ctx.tenant_id
        )
    _add_money(cast, held, TOTAL, "ahead")
    return held


def _press(ctx: ListContext, held: Held, key: str) -> None:
    carry_out(
        ctx,
        SubscriptionContract,
        "buy_next_period",
        UUID(held.ids["subscription"]),
        key=key,
    )


def _dearer(cast: Cast, held: Held) -> None:
    """The rate is 10% from tomorrow: the next period costs 110.00."""
    with cast.staff("setup", SETUP) as ctx:
        publish_rule(
            ctx,
            uuid4(),
            {
                "tax_code_id": UUID(held.ids["tax_code"]),
                "version": 2,
                "effective_from": ctx.now.date() + timedelta(days=1),
                "priority": 1,
                "fact_kind": "sale",
                "recognition_basis_code": "invoice",
                "transaction_side": "output",
                "calculation_method": "percentage",
                "rate": Decimal("0.10"),
                "recoverable_rate": Decimal(0),
            },
        )


def _records(ctx: ListContext) -> list[SubscriptionNextPeriod]:
    return list(
        ctx.db.scalars(
            select(SubscriptionNextPeriod).where(
                SubscriptionNextPeriod.tenant_id == ctx.tenant_id
            )
        )
    )


def _invoices(ctx: ListContext, held: Held) -> int:
    return ctx.db.scalar(
        select(func.count())
        .select_from(BillingDocument)
        .where(
            BillingDocument.tenant_id == ctx.tenant_id,
            BillingDocument.billing_account_id == UUID(held.ids["account_of_customer"]),
        )
    )


def _run_charges(cast: Cast, held: Held):  # type: ignore[no-untyped-def]
    with cast.staff("billing run", of(CHARGE)) as ctx:
        return charge_account(
            ctx,
            UUID(held.ids["account_of_customer"]),
            ctx.now + timedelta(days=32),
            date(2000, 1, 1),
        )


def test_a_dearer_period_waits_and_keeps_its_money(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _ready(cast, monkeypatch)
    with cast.staff("desk", BUYER) as ctx:
        _press(ctx, held, f"case:{held.run}:buy")
    with cast.staff("finance", FINANCE) as ctx:
        (record,) = _records(ctx)
        assert (record.state, record.total) == ("held", Decimal(TOTAL))
    _dearer(cast, held)

    report = _run_charges(cast, held)
    assert report.waiting, "nothing says unpaid: the service runs on without end"
    with cast.staff("finance", FINANCE) as ctx:
        (record,) = _records(ctx)
        assert record.state == "held", "its money was let go"
        (waiting,) = ctx.db.scalars(
            select(FundedChargeInstance).where(
                FundedChargeInstance.tenant_id == ctx.tenant_id,
                FundedChargeInstance.state == "pending",
                FundedChargeInstance.paid_from.is_(None),
            )
        ).all()
        key = key_for_charge_ref(waiting.charge_ref)
        assert waiting_amount(ctx.db, ctx.tenant_id, key) == Decimal("2.50")
        assert _invoices(ctx, held) == 1, "no invoice while it waits"

    _add_money(cast, held, "2.50", "rest")
    _run_charges(cast, held)
    with cast.staff("finance", FINANCE) as ctx:
        (record,) = _records(ctx)
        assert record.state == "used"
        assert _invoices(ctx, held) == 2
        assert balance(ctx, held.ids["account:customer_credit"]) == 0
        assert balance(ctx, held.ids["account:receivable"]) == 0, "a prepaid debt"


def test_two_presses_at_once_set_the_money_aside_once(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _ready(cast, monkeypatch)
    cast.person("desk")
    cast.person("second desk")
    first, second, waited = at_once(
        cast,
        Press("desk", BUYER, lambda ctx: _press(ctx, held, f"case:{held.run}:one")),
        Press(
            "second desk",
            BUYER,
            lambda ctx: _press(ctx, held, f"case:{held.run}:two"),
        ),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    with cast.staff("finance", FINANCE) as ctx:
        assert [(r.state, r.total) for r in _records(ctx)] == [("held", Decimal(TOTAL))]
