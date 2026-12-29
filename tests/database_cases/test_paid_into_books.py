"""Where a named bank's money is booked (D-608). Written, never run.

Rules, and what must stand in the tables:
- money of two banks stands on each bank's own ledger account;
- D-975: a naming takes the money off the account the receipt stands on, not the
  one set for its source today; Undo puts it back there;
- D-976: a receipt in the books through their opening balance only books nothing
  when named, nor on Undo, and is on no list of what isn't booked;
- a refund goes off the bank that was paid;
- a locked month stays shut: the naming is booked on the first open day.

Modules: billing, banking, money flows, accounting. Nothing is off by default
that these need: a company with a bank account is offered "Paid into".
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import FiscalPeriod
from dotmac_banking import account_changes
from dotmac_billing.money_commands import GiveMoneyBack
from dotmac_kernel import booking
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.commands import planted
from sqlalchemy import select

from tests.database_cases.kept_books import book_opening, draft_opening
from tests.database_cases.paid_into import (
    CORRECTOR,
    FINANCE,
    MATCHER,
    company_with_banks,
    entry_days,
    journal_lines,
    ledger_account,
    match,
    move_source,
    namings,
    other_account,
    pay,
    payment,
    receipt,
    say_bank,
    statement_line,
    undo,
)
from tests.database_cases.shared import every_right, needs, refused
from tests.scenarios.books import open_account
from tests.scenarios.journey import act, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import CONTROLLER, SETUP
from tests.scenarios.selling import billing, money

ZERO = Decimal(0)
FORTY, SIXTY = Decimal("40000"), Decimal("60000")


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "banking", "money_flows", "accounting")


def _previous_month() -> date:
    today = datetime.now(UTC).date()
    if today.month == 1:
        pytest.skip("needs an earlier month in the year the books are opened for")
    return (today.replace(day=1) - timedelta(days=1)).replace(day=15)


def test_each_bank_holds_its_own_money_and_refunds_it(cast: Cast) -> None:
    company = company_with_banks(cast, "zenith", "gtb")
    for bank, amount, ref in (
        ("zenith", "40000.00", "A-1"),
        ("gtb", "60000.00", "B-1"),
    ):
        code = company.code(bank)
        with cast.staff("finance", FINANCE) as ctx:
            pay(company, ctx, amount, ref, into=code)
    assert company.stands("ledger:zenith", "ledger:gtb", "source") == {
        "ledger:zenith": FORTY,
        "ledger:gtb": SIXTY,
        "source": ZERO,
    }

    paid = payment(company, "B-1")
    with cast.staff(every_right(cast), CORRECTOR) as ctx:
        billing(
            ctx,
            "billing.payment.bounce",
            GiveMoneyBack(
                settlement_id=paid,
                amount=money("10000.00"),
                occurred_at=ctx.now,
                source_ref="case:refund",
                reason="Made-up reason",
                actor_ref=str(ctx.actor_id),
            ),
            f"{company.key}:refund",
        )
    assert company.stands("ledger:zenith", "ledger:gtb") == {
        "ledger:zenith": FORTY,
        "ledger:gtb": Decimal("50000"),
    }

    # a ledger account a payment names is fixed
    with cast.staff("setup", SETUP) as ctx:
        new = ledger_account(company, ctx, "ledger:new")
    with (
        pytest.raises(ConflictError),
        cast.staff("treasury", frozenset({"banking.account.change"})) as ctx,
    ):
        account_changes.change_ledger_account(
            ctx.db,
            tenant_id=ctx.tenant_id,
            account_id=UUID(company.id("gtb")),
            ledger_account=new,
            reason="Made-up reason",
            actor_id=ctx.actor_id,
        )


def test_the_money_leaves_the_account_the_receipt_stands_on(cast: Cast) -> None:
    """D-975: the source's account is changed between the receipt and the match."""
    company = company_with_banks(cast, "gtb")
    with cast.staff("finance", FINANCE) as ctx:
        pay(company, ctx, "40000.00", "P-975")
    assert company.stands("source") == {"source": FORTY}
    unplaced = other_account(company)
    move_source(company, unplaced)
    line = statement_line(company, "gtb", "40000.00")
    made = receipt(company, line, (payment(company, "P-975"), "40000.00"))

    for round_ in ("first", "second"):
        with cast.staff("matcher", MATCHER) as ctx:
            match(company, ctx, made)
        assert company.stands("source", "own:unplaced", "ledger:gtb") == {
            "source": ZERO,
            "own:unplaced": ZERO,
            "ledger:gtb": FORTY,
        }, round_
        with cast.staff("matcher", MATCHER) as ctx:
            undo(company, ctx, made)
        assert company.stands("source", "own:unplaced", "ledger:gtb") == {
            "source": FORTY,
            "own:unplaced": ZERO,
            "ledger:gtb": ZERO,
        }, round_
        # an undone receipt stays: the line is given again by a new one
        if round_ == "first":
            made = receipt(company, line, (payment(company, "P-975"), "40000.00"))
    code = company.code("gtb")
    assert [row[:2] for row in namings(company)] == [
        ("", code),
        (code, ""),
        ("", code),
        (code, ""),
    ]


def test_a_receipt_in_the_opening_balance_books_nothing(cast: Cast) -> None:
    """D-976. The payment is recorded while the application keeps no accounts
    (stand-in: the keeper such an application binds), dated last month; the opening
    balances of that month's last day are booked after it, so they hold it."""
    earlier = _previous_month()
    company = company_with_banks(cast, "gtb")
    with planted(booking, "_ledger", booking.OrderKeeper()):
        with cast.staff("finance", FINANCE) as ctx:
            pay(company, ctx, "40000.00", "P-976", on=earlier.isoformat())
    today = datetime.now(UTC).date()
    admin = every_right(cast)
    with cast.staff(admin, frozenset()) as ctx:
        open_account(ctx, company.held, "starting", "owed")
        act(
            ctx,
            company.held,
            f"{company.key}:starting",
            "own:starting",
            "account",
            "use_for",
            values={"use": "opening", "value": "", "why": ""},
        )
    draft_opening(
        cast,
        company.held,
        company.key,
        "balances",
        today.replace(day=1) - timedelta(days=1),
        ((company.source, "40000.00", ""),),
    )
    with cast.staff(admin, frozenset()) as ctx:
        book_opening(ctx, company.held, company.key, "balances")
    opened = journal_lines(company)
    assert opened == 2
    rights = CONTROLLER | {"accounting.settings.manage"}
    with cast.staff("controller", rights) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= today,
                FiscalPeriod.end_date >= today,
            )
        ).one()
        carry_out(
            ctx,
            FiscalPeriod,
            "book_kept",
            UUID(str(month)),
            key=f"{company.key}:kept",
        )
    assert journal_lines(company) == opened, "left to the opening balance"

    line = statement_line(company, "gtb", "40000.00")
    made = receipt(company, line, (payment(company, "P-976"), "40000.00"))
    with cast.staff("matcher", MATCHER) as ctx:
        match(company, ctx, made)
    assert journal_lines(company) == opened, "the opening figure already holds it"
    assert namings(company) == [("", company.code("gtb"), 0)]
    with cast.staff("matcher", MATCHER) as ctx:
        undo(company, ctx, made)
    assert journal_lines(company) == opened
    assert [row[2] for row in namings(company)] == [0, 0]
    with cast.staff("accounts", frozenset({"accounting.period.open"})) as ctx:
        waiting = [
            order
            for order in booking.kept_not_sent(ctx.db, ctx.tenant_id)
            if order.kind == "payment_bank"
        ]
    assert waiting == [], "a naming that moves nothing is not waiting to be booked"


def test_a_locked_month_is_not_opened(cast: Cast) -> None:
    earlier = _previous_month()
    company = company_with_banks(cast, "gtb")
    with cast.staff("finance", FINANCE) as ctx:
        pay(company, ctx, "40000.00", "P-lock", on=earlier.isoformat())
    with cast.staff("controller", CONTROLLER) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= earlier,
                FiscalPeriod.end_date >= earlier,
            )
        ).one()
        carry_out(ctx, FiscalPeriod, "close", UUID(str(month)), key=f"{company.key}:c")
    paid, code = payment(company, "P-lock"), company.code("gtb")
    with cast.staff("finance", FINANCE) as ctx:
        say_bank(company, ctx, paid, code, "say")
    assert company.stands("source", "ledger:gtb") == {
        "source": ZERO,
        "ledger:gtb": FORTY,
    }
    first_open = datetime.now(UTC).date().replace(day=1)
    assert [day >= first_open for day in entry_days(company, "ledger:gtb")] == [True]


def test_changing_a_booked_bank_asks_the_take_back_right(cast: Cast) -> None:
    company = company_with_banks(cast, "zenith", "gtb")
    zenith, gtb = company.code("zenith"), company.code("gtb")
    with cast.staff("finance", FINANCE) as ctx:
        pay(company, ctx, "40000.00", "P-move", into=zenith)
    paid = payment(company, "P-move")
    refused(
        cast,
        "finance",
        FINANCE,
        lambda ctx: say_bank(company, ctx, paid, gtb, "no"),
        # the page says which action was not allowed
        "name_bank",
    )
    assert company.stands("ledger:zenith", "ledger:gtb") == {
        "ledger:zenith": FORTY,
        "ledger:gtb": ZERO,
    }
    with cast.staff(every_right(cast), CORRECTOR) as ctx:
        say_bank(company, ctx, paid, gtb, "yes")
    assert company.stands("ledger:zenith", "ledger:gtb") == {
        "ledger:zenith": ZERO,
        "ledger:gtb": FORTY,
    }
