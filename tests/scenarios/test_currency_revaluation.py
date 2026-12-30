"""A day's rate is entered, dollars are paid in, and at the new closing rate
the month is revalued, booked and taken back.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting import month_end
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_accounting.models import JournalEntry, JournalLine
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios import dollars
from tests.scenarios.books import open_account, open_ahead, open_books
from tests.scenarios.dollars import REVALUES
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FX_RATES, SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E6")
def test_dollars_are_revalued_at_the_closing_rate(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    earlier = today - timedelta(days=1)
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        # taken back the day after the closing day, which may be next year's
        open_ahead(ctx, held, 1, f"{key}:ahead")
        sales = open_account(ctx, held, "sales", "income")
        difference = open_account(ctx, held, "currency_difference", "cost")
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            difference,
            tenant_id=ctx.tenant_id,
        )
        cash = held.ids["account:cash"]
    for name, day, rate in (("first", earlier, "1500"), ("closing", today, "1600")):
        with cast.staff("rates", FX_RATES) as ctx:
            given = {
                "base_currency": "USD",
                "quote_currency": "NGN",
                "rate": rate,
                "rate_day": day.isoformat(),
            }
            make(ctx, held, f"{key}:{name}", name, "exchange_rate", given=given)
    booked(
        cast,
        held,
        f"{key}:dollars",
        "dollars",
        earlier,
        ((cash, sales, "10.00"),),
        currency="USD",
    )
    with cast.staff("finance", REVALUES) as ctx:
        before = balance(ctx, cash)
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "revaluation",
            given={"as_of": today.isoformat()},
        )
        make(
            ctx,
            held,
            f"{key}:rate",
            "usd",
            "revaluation_rate",
            given={"revaluation_id": held.ids["run"], "currency_code": "USD"},
        )
        act(ctx, held, f"{key}:book", "run", "revaluation", "book")
    with cast.staff("finance", REVALUES) as ctx:
        # booked for the closing day and taken back the next: ten dollars at
        # 1,500 are 1,000 more at 1,600 on the closing day itself
        on_the_day = ctx.db.scalar(
            select(
                func.sum(JournalLine.debit_functional - JournalLine.credit_functional)
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_id)
            .where(
                JournalLine.tenant_id == ctx.tenant_id,
                JournalLine.account_id == UUID(cash),
                JournalEntry.posting_date <= today,
            )
        )
        assert on_the_day == before + Decimal("1000.00"), on_the_day
        assert balance(ctx, cash) == before, "the revaluation did not net out"
        assert balance(ctx, held.ids["own:currency_difference"]) == Decimal(0)
        act(
            ctx,
            held,
            f"{key}:reverse",
            "run",
            "revaluation",
            "reverse",
            values={"why": "walk"},
        )


@pytest.mark.journey("E6")
def test_an_open_dollar_bill_is_named_marked_revalued_and_paid(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    accounts = dollars.dollar_bill(cast, held, key, today)
    owed, difference = accounts["owed"], accounts["difference"]

    def named() -> list[str]:
        with cast.staff("finance", REVALUES) as ctx:
            found = month_end._ForeignBalances().open_in(
                ctx.db, ctx.tenant_id, today.replace(day=1), today
            )
            return [record for _, _, record in found]

    def on_the_day() -> Decimal:
        with cast.staff("finance", REVALUES) as ctx:
            return ctx.db.scalar(
                select(
                    func.sum(
                        JournalLine.debit_functional - JournalLine.credit_functional
                    )
                )
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_id)
                .where(
                    JournalLine.tenant_id == ctx.tenant_id,
                    JournalLine.account_id == UUID(owed),
                    JournalEntry.posting_date <= today,
                )
            )

    assert owed in named()
    dollars.mark_revalued(cast, held, f"{key}:mark", "own:owed")
    assert owed not in named()
    dollars.revalue(cast, held, f"{key}:month", today, "1600")
    assert on_the_day() == Decimal("-160000.00")
    with cast.staff("finance", REVALUES) as ctx:
        # taken back the day after
        assert balance(ctx, owed) == Decimal("-150000.00")
    dollars.rate(cast, held, f"{key}:paid-at", "paid_at", today, "1650")
    dollars.pay(cast, held, f"{key}:payment", "payment", accounts["bank"], "100.00")
    with cast.staff("finance", REVALUES) as ctx:
        assert balance(ctx, owed) == Decimal(0)
        assert balance(ctx, difference) == Decimal("15000.00")
