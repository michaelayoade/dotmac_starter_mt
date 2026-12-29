"""A new tariff: a price from tomorrow for new sales leaves who already has the
plan alone; a price for running customers too is mailed to them, taken by a new
sale at once, and charged to who has the plan from their next period, by the run
with charging switched on.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.settings import PRICE_NOTICE_DAYS
from sqlalchemy import func, select

from tests.scenarios.books import open_ahead, open_books
from tests.scenarios.charging_pressed import (
    charged_by_run,
    periods,
    run_charges,
    waiting_is_paid,
)
from tests.scenarios.invoiced import company_and_area
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FINANCE, OFFICE, PRICE_PLAN, SETUP, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _pay,
    _plan,
    _tax_code,
    _terms,
    new_customer,
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _sold_to(cast: Cast, into: Held, mail_to: str, later: int = 0) -> None:
    """A new customer with the plan at the newest price, starting ``later``
    days after today."""
    with cast.acting("desk", "agent") as ctx:
        made = new_customer(
            ctx,
            "Walk",
            f"Tariff {into.run[:8]}",
            email=mail_to,
            area=into.ids["area"],
        )
    into.ids["customer"] = str(made.account.id)
    with cast.staff("walk account", OFFICE) as ctx:
        _account(ctx, into, f"walk:{into.run}:account")
    with cast.staff("walk subscribe", OFFICE) as ctx:
        # at the price on sale now: the newest the plan has
        price = ctx.db.scalars(
            select(OfferVersionPrice.id)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == UUID(into.ids["plan"]),
            )
            .order_by(OfferVersion.version.desc())
            .limit(1)
        ).one()
        make(
            ctx,
            into,
            f"walk:{into.run}:subscribe",
            "subscription",
            "subscription",
            given={
                "customer_id": into.ids["customer"],
                "price": str(price),
                "invoice_every": "month:1",
                "billed": "advance",
                "starts_on": (ctx.now.date() + timedelta(days=later)).isoformat(),
                "tax_category": "none",
                "price_includes_tax": "false",
                "agreed_amount": "",
            },
        )


def _newcomer(held: Held) -> Held:
    """What a second sale starts from: all the first has but the customer."""
    newcomer = Held()
    newcomer.ids.update(
        {
            k: v
            for k, v in held.ids.items()
            if k not in ("customer", "subscription", "account_of_customer", "charging")
        }
    )
    return newcomer


@pytest.mark.journey("J19")
def test_a_new_tariff(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        carry_out(
            ctx,
            Offer,
            "put_on_sale",
            UUID(held.ids["plan"]),
            key=f"{key}:price",
            values={
                "price_is": "catalog_price",
                "amount": "120.00",
                "price_who": "new",
                "currency": "NGN",
                "on_sale_from": tomorrow.isoformat(),
            },
        )
    with cast.staff("finance", FINANCE) as ctx:
        prices = ctx.db.scalar(
            select(func.count())
            .select_from(OfferVersionPrice)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == UUID(held.ids["plan"]),
            )
        )
        assert prices == 2, "the old price is gone or the new one is not there"
        invoices = ctx.db.scalar(
            select(func.count())
            .select_from(BillingDocument)
            .where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id
                == UUID(held.ids["account_of_customer"]),
            )
        )
        assert invoices == 1, "a new price charged an old customer again"
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal(PRICE)
        assert _lines(ctx, held.ids["subscription"]) == [Decimal(PRICE)]

    # a sale that starts tomorrow takes the new price
    newcomer = _newcomer(held)
    _sold_to(cast, newcomer, f"tomorrow-{newcomer.run[:8]}@example.com", later=1)
    with cast.staff("finance", FINANCE) as ctx:
        assert _lines(ctx, newcomer.ids["subscription"]) == [Decimal("120")]
        assert _lines(ctx, held.ids["subscription"]) == [Decimal(PRICE)]


def _lines(ctx, contract: str) -> list[Decimal]:  # type: ignore[no-untyped-def]
    """The unit price of each line the subscription runs on now."""
    return list(
        ctx.db.scalars(
            select(SubscriptionContractLine.unit_price)
            .join(
                SubscriptionContractVersion,
                SubscriptionContractVersion.id
                == SubscriptionContractLine.contract_version_id,
            )
            .where(
                SubscriptionContractVersion.tenant_id == ctx.tenant_id,
                SubscriptionContractVersion.contract_id == UUID(contract),
                SubscriptionContractVersion.state == "effective",
            )
        )
    )


@pytest.mark.journey("J19")
def test_a_new_price_reaches_new_and_running_customers(
    cast: Cast, database: dict[str, str], reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"tariff-{held.run[:8]}@example.com"
    boss = ("first administrator", "staff")
    today = datetime.now(UTC).date()

    for name, rights, step in (
        ("books", SETUP, open_books),
        ("terms", SETUP, _terms),
        ("plan", SETUP, _plan),
        ("tax", SETUP, _tax_code),
    ):
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    company_and_area(cast, held, f"{key}:company")

    with cast.staff("setup", SETUP) as ctx:
        open_ahead(ctx, held, 33, f"{key}:ahead")
    _sold_to(cast, held, address)
    for name, rights, step in (
        ("pay", FINANCE, _pay),
        ("activate", OFFICE, _activate),
    ):
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    charged_by_run(cast, held, key)

    def invoices() -> int:
        with cast.acting("accountant", "accountant") as ctx:
            return ctx.db.scalar(
                select(func.count())
                .select_from(BillingDocument)
                .where(
                    BillingDocument.tenant_id == ctx.tenant_id,
                    BillingDocument.billing_account_id
                    == UUID(held.ids["account_of_customer"]),
                )
            )

    def revenue() -> Decimal:
        with cast.acting("accountant", "accountant") as ctx:
            return balance(ctx, held.ids["account:revenue"])

    assert (invoices(), revenue()) == (1, -Decimal(PRICE))

    with mail_server(cast, database, reaches="test") as mail:
        mail.deliver()  # what earlier steps queued
        with cast.acting(*boss) as ctx:
            upsert_by_key(
                ctx.db,
                PRICE_NOTICE_DAYS.domain,
                PRICE_NOTICE_DAYS.key,
                0,
                tenant_id=ctx.tenant_id,
            )
        with cast.acting(*boss) as ctx:
            carry_out(
                ctx,
                Offer,
                "put_on_sale",
                UUID(held.ids["plan"]),
                key=f"{key}:price",
                values={
                    "price_is": "catalog_price",
                    "amount": "120.00",
                    "price_who": "running",
                    "currency": "NGN",
                    "on_sale_from": today.isoformat(),
                },
            )
        told = [one for one in mail.deliver() if one.address == address]
        assert len(told) == 1 and "120" in told[0].text, f"not told: {told}"
    assert (invoices(), revenue()) == (1, -Decimal(PRICE)), "the price press booked"

    # a new sale takes the new price; who has it keeps theirs for this period
    newcomer = _newcomer(held)
    _sold_to(cast, newcomer, f"newcomer-{newcomer.run[:8]}@example.com")
    with cast.acting(*boss) as ctx:
        assert _lines(ctx, newcomer.ids["subscription"]) == [Decimal("120")]
        assert _lines(ctx, held.ids["subscription"]) == [Decimal(PRICE)]

    def amount(period) -> Decimal:  # type: ignore[no-untyped-def]
        with cast.acting("accountant", "accountant") as ctx:
            return ctx.db.scalars(
                select(BillingDocument.grand_total).where(
                    BillingDocument.id == period.invoice_id
                )
            ).one()

    def stands(sold: Decimal) -> None:
        with cast.acting("accountant", "accountant") as ctx:
            assert balance(ctx, held.ids["account:revenue"]) == -sold
            assert balance(ctx, held.ids["account:receivable"]) == 0, (
                "a prepaid customer owes nothing"
            )

    def pays(who: Held, step: str) -> None:
        who.ids["pay_amount"] = "120.00"
        with cast.staff("walk pay", FINANCE) as ctx:
            _pay(ctx, who, f"{key}:{step}")
        waiting_is_paid(cast)

    # the newcomer pays the new price and is charged it
    pays(newcomer, "newcomer:pay")
    with cast.staff("walk activate", OFFICE) as ctx:
        _activate(ctx, newcomer, f"{key}:newcomer:activate")
    run_charges(cast)
    [theirs] = periods(cast, newcomer)
    assert theirs.invoice_id and amount(theirs) == Decimal("120.00"), theirs
    stands(Decimal("220.00"))

    # the next period of who had the plan is charged at the new price
    pays(held, "next")
    run_charges(cast, later=timedelta(days=32))
    first, second = periods(cast, held)
    assert amount(first) == Decimal(PRICE), "the first period's invoice changed"
    assert second.invoice_id and amount(second) == Decimal("120.00"), second
    _, unpaid = periods(cast, newcomer)
    assert unpaid.state == "waiting", f"charged with no money: {unpaid}"
    stands(Decimal("340.00"))
    run_charges(cast, later=timedelta(days=32))
    waiting_is_paid(cast)
    stands(Decimal("340.00"))
