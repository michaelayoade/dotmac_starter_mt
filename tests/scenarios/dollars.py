"""A bill in dollars, its payments and the month's revaluation, for the walks.
Made-up data.
"""

from __future__ import annotations

from datetime import date

from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_kernel.settings_resolver import upsert_by_key

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_ahead, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FX_RATES, SETUP
from tests.scenarios.supplying import approve_payment, by_hand, withholds_nothing
from tests.scenarios.test_supplier_is_paid import _supplier

REVALUES = frozenset(
    {
        "accounting.account.read",
        "accounting.revaluation.read",
        "accounting.revaluation.run",
        "fx_policy.rate.read",
    }
)


def rate(cast: Cast, held: Held, key: str, name: str, day: date, said: str) -> None:
    """The day's rate of one dollar; the one recorded last counts."""
    with cast.staff("rates", FX_RATES) as ctx:
        given = {
            "base_currency": "USD",
            "quote_currency": "NGN",
            "rate": said,
            "rate_day": day.isoformat(),
        }
        make(ctx, held, key, name, "exchange_rate", given=given)


def dollar_bill(cast: Cast, held: Held, key: str, today: date) -> dict[str, str]:
    """A booked bill of 100.00 USD at 1500, and the accounts it stands on."""
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        # a revaluation is taken back the next day, which may be next year's
        open_ahead(ctx, held, 1, f"{key}:ahead")
        accounts = {
            "difference": open_account(ctx, held, "currency_difference", "cost"),
            "owed": open_account(ctx, held, "owed", "owed"),
            "cost": open_account(ctx, held, "expense", "cost"),
            "bank": open_account(ctx, held, "bank", "asset"),
        }
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            accounts["difference"],
            tenant_id=ctx.tenant_id,
        )
    rate(cast, held, f"{key}:day-rate", "day_rate", today, "1500")
    with cast.staff("bill clerk", roles.of(roles.TYPE_BILL)) as ctx:
        given = {
            "supplier": _supplier(ctx, held),
            "liability_account": accounts["owed"],
            "currency_code": "USD",
        }
        line = {
            "billed": "1",
            "unit_price": "100.00",
            "tax": "",
            "expense_account": accounts["cost"],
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
    return accounts


def pay(cast: Cast, held: Held, key: str, name: str, bank: str, amount: str) -> None:
    """``amount`` dollars of the bill, approved and paid at the day's rate."""
    with cast.staff("payer", roles.of(roles.PREPARE_PAYMENT)) as ctx:
        given = {
            "supplier": _supplier(ctx, held),
            "currency_code": "USD",
            "paid_from_account": bank,
        }
        line = {"bill": held.ids["bill"], "pay": amount}
        make(
            ctx,
            held,
            key,
            name,
            "supplier_payment",
            given=given,
            lines={"supplier_payment_line": [line]},
        )
    with cast.staff("approver", roles.of(roles.APPROVE_PAYMENT)) as ctx:
        withholds_nothing(ctx)
        approve_payment(ctx, held, f"{key}:approve", name)
    with cast.staff("payer", roles.of(roles.PAY_SUPPLIER)) as ctx:
        said = by_hand(ctx, held, name)
        act(ctx, held, f"{key}:pay", name, "supplier_payment", "pay", values=said)


def mark_revalued(cast: Cast, held: Held, key: str, name: str) -> None:
    """ "Use for" on the account's page."""
    with cast.staff("setup", SETUP) as ctx:
        act(
            ctx,
            held,
            key,
            name,
            "account",
            "use_for",
            values={"use": "revalued", "value": "", "why": ""},
        )


def revalue(cast: Cast, held: Held, key: str, day: date, closing: str) -> None:
    """Booked at ``day`` at the closing rate."""
    rate(cast, held, f"{key}:closing", "closing", day, closing)
    with cast.staff("finance", REVALUES) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "revaluation",
            given={"as_of": day.isoformat()},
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
