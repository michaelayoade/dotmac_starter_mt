"""A bill of 100.00 USD booked at 1500 and paid at the day's 1600: the 10000.00
between the rates is in currency gain and loss, what is owed ends at nothing,
and taking the payment back takes the difference back with it. Made-up data.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios import dollars, roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FX_RATES, SETUP
from tests.scenarios.supplying import approve_payment, by_hand, withholds_nothing
from tests.scenarios.test_supplier_is_paid import _supplier


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E18")
def test_a_payment_at_another_rate_books_the_difference(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        difference = open_account(ctx, held, "currency_difference", "cost")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        bank = open_account(ctx, held, "bank", "asset")
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            difference,
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("rates", FX_RATES) as ctx:
        given = {
            "base_currency": "USD",
            "quote_currency": "NGN",
            "rate": "1600",
            "rate_day": today,
        }
        make(ctx, held, f"{key}:rate", "rate", "exchange_rate", given=given)
    # a rate other than the day's asks the person's own grant
    cast.hired("buyer with rates", "accountant")
    with cast.staff("buyer with rates", roles.of(roles.TYPE_BILL)) as ctx:
        given = {
            "supplier": _supplier(ctx, held),
            "liability_account": owed,
            "currency_code": "USD",
            "rate": "1500",
            "rate_reason": "Made-up agreed rate",
        }
        line = {
            "billed": "1",
            "unit_price": "100.00",
            "tax": "",
            "expense_account": cost,
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given=given,
            lines={"supplier_bill_line": [line]},
        )
    with cast.staff("booker", roles.of(roles.BOOK_BILL)) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    with cast.staff("payer", roles.of(roles.PREPARE_PAYMENT)) as ctx:
        given = {
            "supplier": _supplier(ctx, held),
            "currency_code": "USD",
            "paid_from_account": bank,
        }
        make(
            ctx,
            held,
            f"{key}:payment",
            "payment",
            "supplier_payment",
            given=given,
            lines={
                "supplier_payment_line": [{"bill": held.ids["bill"], "pay": "100.00"}]
            },
        )
    with cast.staff("approver", roles.of(roles.APPROVE_PAYMENT)) as ctx:
        withholds_nothing(ctx)
        approve_payment(ctx, held, f"{key}:approve")
    with cast.staff("payer", roles.of(roles.PAY_SUPPLIER)) as ctx:
        said = by_hand(ctx, held)
        act(ctx, held, f"{key}:pay", "payment", "supplier_payment", "pay", values=said)
    reads = frozenset({"accounting.account.read"})
    with cast.staff("accounts", reads) as ctx:
        assert balance(ctx, difference) == Decimal("10000.00")
        assert balance(ctx, owed) == Decimal(0)
    reverses = frozenset(
        {"payables.supplier_payment.read", "payables.supplier_payment.reverse"}
    )
    with cast.staff("payer", reverses) as ctx:
        act(
            ctx,
            held,
            f"{key}:reverse",
            "payment",
            "supplier_payment",
            "reverse",
            values={"why": "walk", "on_day": datetime.now(UTC).date().isoformat()},
        )
    with cast.staff("accounts", reads) as ctx:
        assert balance(ctx, difference) == Decimal(0)


@pytest.mark.journey("E18")
def test_two_parts_at_two_rates_and_a_revaluation_between(cast: Cast) -> None:
    """100.00 USD at 1500: 40.00 paid at 1600, the rest revalued at 1700 and
    paid at 1650; then the first part is taken back."""
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    accounts = dollars.dollar_bill(cast, held, key, today)
    difference, owed = accounts["difference"], accounts["owed"]
    dollars.rate(cast, held, f"{key}:first", "first", today, "1600")
    dollars.pay(cast, held, f"{key}:part", "part", accounts["bank"], "40.00")
    dollars.mark_revalued(cast, held, f"{key}:mark", "own:owed")
    dollars.revalue(cast, held, f"{key}:month", today, "1700")
    dollars.rate(cast, held, f"{key}:second", "second", today, "1650")
    dollars.pay(cast, held, f"{key}:rest", "rest", accounts["bank"], "60.00")
    reads = frozenset({"accounting.account.read"})
    with cast.staff("accounts", reads) as ctx:
        # 40 x 100 and 60 x 150; the revaluation's two days come to nothing
        assert balance(ctx, difference) == Decimal("13000.00")
        assert balance(ctx, owed) == Decimal(0)
    reverses = frozenset(
        {"payables.supplier_payment.read", "payables.supplier_payment.reverse"}
    )
    with cast.staff("payer", reverses) as ctx:
        act(
            ctx,
            held,
            f"{key}:reverse",
            "part",
            "supplier_payment",
            "reverse",
            values={"why": "walk", "on_day": today.isoformat()},
        )
    with cast.staff("accounts", reads) as ctx:
        assert balance(ctx, difference) == Decimal("9000.00")
        assert balance(ctx, owed) == Decimal("-60000.00")
