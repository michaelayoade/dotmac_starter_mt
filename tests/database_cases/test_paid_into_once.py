"""The same money counts a bank once (D-608 repairs). Written, never run.

Rules, and what must stand in the tables:
- D-977: a payment named into a bank and then matched with the bank's line counts
  the bank once; with both presses at once (match, book the line) one is refused;
- D-977: a line of a named, unmatched payment is not booked without a reason, and
  the comparison with the statement names the payment's sum;
- D-978: two transfer slips of one invoice, into two banks: each on its own bank;
- D-1017: the line booked first,
  or at the same second, then the payment recorded into that bank: refused
  without a reason;
- two people naming one payment at once make one naming.

Modules: billing, banking, money flows, accounting, payments. Stand-in: the bank
(its statement lines are made up). Nothing needed here is off by default.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking import ledger_compare
from dotmac_banking.models import BankStatementLine, MatchDecision
from sqlalchemy import func, select

from tests.database_cases.paid_into import (
    BOOKER,
    FINANCE,
    MATCHER,
    Company,
    add_bank,
    book_line,
    company_with_banks,
    match,
    namings,
    other_account,
    pay,
    payment,
    receipt,
    say_bank,
    statement_line,
)
from tests.database_cases.shared import Press, at_once, every_right, needs, refused
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SLIP_DESK, of
from tests.scenarios.test_transfer_proof import invoice_of

ZERO = Decimal(0)
FORTY = Decimal("40000")
#: A part of the words `_book_blocked` says for D-977.
NAMED = "recorded as paid into this bank"


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "banking", "money_flows", "accounting", "payments")


def _ready(cast: Cast) -> tuple[Company, str, UUID]:
    """GTB, an account that is no bank's, and its line of 40,000."""
    company = company_with_banks(cast, "gtb")
    unplaced = other_account(company)
    return company, unplaced, statement_line(company, "gtb", "40000.00")


def _record(company: Company, reference: str) -> None:
    code = company.code("gtb")
    with company.cast.staff("finance", FINANCE) as ctx:
        pay(company, ctx, "40000.00", reference, into=code)


def _counted_once(company: Company) -> None:
    assert company.stands("ledger:gtb", "own:unplaced", "source") == {
        "ledger:gtb": FORTY,
        "own:unplaced": ZERO,
        "source": ZERO,
    }


def _accepted(company: Company) -> int:
    with company.cast.staff("reconciler", MATCHER) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(MatchDecision)
            .where(
                MatchDecision.tenant_id == ctx.tenant_id,
                MatchDecision.status == "accepted",
            )
        )


def test_a_payment_booked_before_and_matched_later_counts_once(cast: Cast) -> None:
    company, unplaced, line = _ready(cast)
    _record(company, "O-1")
    made = receipt(company, line, (payment(company, "O-1"), "40000.00"))
    with cast.staff("matcher", MATCHER) as ctx:
        match(company, ctx, made)
    _counted_once(company)
    # a matched line can't be booked, with a reason or without
    refused(
        cast,
        every_right(cast),
        BOOKER,
        lambda ctx: book_line(company, ctx, line, unplaced, "Made-up reason"),
        "matched",
    )
    _counted_once(company)


@pytest.mark.parametrize("order", ["match first", "book first"])
def test_match_and_book_at_once(cast: Cast, order: str) -> None:
    company, unplaced, line = _ready(cast)
    _record(company, "O-2")
    made = receipt(company, line, (payment(company, "O-2"), "40000.00"))
    matching = Press("matcher", MATCHER, lambda ctx: match(company, ctx, made))
    booking = Press(
        every_right(cast),
        BOOKER,
        lambda ctx: book_line(company, ctx, line, unplaced),
    )
    cast.person("matcher")  # not the administrator
    presses = (matching, booking) if order == "match first" else (booking, matching)
    first, second, waited = at_once(cast, *presses)
    if order == "match first":
        assert first.error is None and second.error is not None, (first, second)
        assert waited, "the two never met: nothing is proven"
    else:
        # booking a named payment's line without a reason is refused by itself
        assert first.error is not None and second.error is None, (first, second)
    _counted_once(company)
    assert _accepted(company) == 1


def test_a_line_of_a_named_unmatched_payment_asks_why(cast: Cast) -> None:
    company, unplaced, line = _ready(cast)
    _record(company, "O-3")
    refused(
        cast,
        every_right(cast),
        BOOKER,
        lambda ctx: book_line(company, ctx, line, unplaced),
        NAMED,
    )
    _counted_once(company)
    with cast.staff("reconciler", MATCHER) as ctx:
        found = [
            bank.found
            for bank in ledger_compare.banks(
                ctx.db, ctx.tenant_id, datetime.now(UTC).date()
            )
            if UUID(company.id("gtb")) in bank.accounts
        ]
    assert len(found) == 1, found
    causes = dict(found[0].causes)
    assert causes["payments recorded as paid into it, not matched"] == FORTY

    # said to be something else: booked, and the sum stays named and unexplained
    with cast.staff(every_right(cast), BOOKER) as ctx:
        book_line(company, ctx, line, unplaced, "Made-up: another receipt")
    assert company.stands("ledger:gtb") == {"ledger:gtb": FORTY * 2}
    with cast.staff("reconciler", MATCHER) as ctx:
        (after,) = [
            bank.found
            for bank in ledger_compare.banks(
                ctx.db, ctx.tenant_id, datetime.now(UTC).date()
            )
            if UUID(company.id("gtb")) in bank.accounts
        ]
    assert dict(after.causes)["payments recorded as paid into it, not matched"] == FORTY
    assert after.unexplained != 0, "a cause named is not a difference explained"


def test_a_line_booked_first_then_the_payment_asks_why(cast: Cast) -> None:
    """D-1017."""
    company, unplaced, line = _ready(cast)
    with cast.staff(every_right(cast), BOOKER) as ctx:
        book_line(company, ctx, line, unplaced)
    code = company.code("gtb")
    refused(
        cast,
        "finance",
        FINANCE,
        lambda ctx: pay(company, ctx, "40000.00", "O-4", into=code),
        "bank",
    )
    assert company.stands("ledger:gtb") == {"ledger:gtb": FORTY}
    assert company.stands("own:unplaced")["own:unplaced"] == -FORTY


def test_a_line_booked_and_the_payment_recorded_at_once(cast: Cast) -> None:
    """D-1017: the two need a lock of the bank to see each other."""
    company, unplaced, line = _ready(cast)
    code = company.code("gtb")
    cast.person("finance")
    first, second, _ = at_once(
        cast,
        Press(
            every_right(cast),
            BOOKER,
            lambda ctx: book_line(company, ctx, line, unplaced),
        ),
        Press(
            "finance",
            FINANCE,
            lambda ctx: pay(company, ctx, "40000.00", "O-5", into=code),
        ),
    )
    assert first.error is None, first.error
    assert second.error is not None, "the bank was counted twice without a question"
    assert company.stands("ledger:gtb") == {"ledger:gtb": FORTY}


def test_two_people_name_one_payment_at_once(cast: Cast) -> None:
    company = company_with_banks(cast, "gtb")
    with cast.staff("finance", FINANCE) as ctx:
        pay(company, ctx, "40000.00", "O-6")
    paid, code = payment(company, "O-6"), company.code("gtb")
    cast.person("finance")
    cast.person("agent two")
    first, second, waited = at_once(
        cast,
        Press("finance", FINANCE, lambda ctx: say_bank(company, ctx, paid, code, "1")),
        Press(
            "agent two", FINANCE, lambda ctx: say_bank(company, ctx, paid, code, "2")
        ),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    assert namings(company) == [("", code, 2)]
    assert company.stands("ledger:gtb", "source") == {
        "ledger:gtb": FORTY,
        "source": ZERO,
    }


def test_each_slip_stands_on_its_own_bank(cast: Cast) -> None:
    """D-978: one invoice of 107.50 paid by two transfers into two banks."""
    held = Held()
    key = f"case:{held.run}"
    invoiced(cast, held, key, "postpaid")
    company = Company(cast, held, key)
    for bank, amount in (("zenith", "40.00"), ("gtb", "67.50")):
        add_bank(company, bank)
        line = statement_line(company, bank, amount)
        with cast.staff("cashier", of(SLIP_DESK)) as ctx:
            make(
                ctx,
                held,
                f"{key}:slip:{bank}",
                f"slip:{bank}",
                "transfer_slip",
                given={
                    "submitted_reference": f"{bank}-{held.run[:8]}-{amount}",
                    "document_reference": f"made-up-{bank}",
                    "invoice": str(invoice_of(ctx, held)),
                    "amount": amount,
                },
            )
        with cast.staff("cashier", of(SLIP_DESK)) as ctx:
            act(
                ctx,
                held,
                f"{key}:approve:{bank}",
                f"slip:{bank}",
                "transfer_slip",
                "approve",
                values={"line": str(line)},
            )
        with cast.staff("reconciler", MATCHER) as ctx:
            assert ctx.db.get(BankStatementLine, line).is_matched
    assert company.stands("ledger:zenith", "ledger:gtb") == {
        "ledger:zenith": Decimal("40.00"),
        "ledger:gtb": Decimal("67.50"),
    }
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owing"
