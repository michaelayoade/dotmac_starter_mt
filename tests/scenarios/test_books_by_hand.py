"""Opening balances are loaded, a journal is repeated by itself, stopped and taken
up again, and a budget is set.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from dotmac_accounting import repeats
from dotmac_accounting.budgets import budget_rows
from dotmac_accounting.models import JournalEntry, JournalRepeat
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import planted, refused_saying
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
    open_year,
)
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance


class _Later(datetime):
    """The clock 62 days on: the repeats' job asks it."""

    @classmethod
    def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
        return datetime.now(tz) + timedelta(days=62)


def _made(cast: Cast) -> int:
    """What the daily job of repeated entries says it made."""
    outcome = cast.run_job("accounting", "accounting.repeat_journals")
    return outcome.counters["made"]  # type: ignore[attr-defined]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E5", "E8")
@pytest.mark.journey("E72")
def test_balances_repeats_and_a_budget(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    # the first of last month, so that the first repeat is already due
    day = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*HEAD) as ctx:
        # the repeats below are made up to 62 days ahead
        ahead = today + timedelta(days=62)
        open_year(ctx, held, ahead.year, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        bank = open_account(ctx, held, "opening_bank", "asset")
        owed = open_account(ctx, held, "opening_owed", "owed")
        rent = open_account(ctx, held, "rent", "cost")

    # opening balances: 1000.00 in the bank, 1000.00 owed, of the day before the
    # journal below: a journal of their own day is refused (D-2535)
    before = day - timedelta(days=1)
    with cast.acting(*HEAD) as ctx:
        # in February that is a day of last year
        open_year(ctx, held, before.year, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:set",
            "set",
            "opening_set",
            given={
                "account_set": f"walk-{held.run[:8]}",
                "as_of": before.isoformat(),
                "currency_code": "NGN",
            },
        )
    with (
        cast.acting(*ACCOUNTANT) as ctx,
        refused_saying("not an exact NGN amount (2 decimal places)"),
    ):
        # never kept, and never rounded (D-2493)
        make(
            ctx,
            held,
            f"{key}:odd",
            "odd",
            "opening_line",
            given={
                "set_id": held.ids["set"],
                "account_id": bank,
                "debit": "1000.005",
                "credit": "",
            },
        )
    for name, account, debit, credit in (
        ("in", bank, "1000.00", ""),
        ("out", owed, "", "1000.00"),
    ):
        with cast.acting(*ACCOUNTANT) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "opening_line",
                given={
                    "set_id": held.ids["set"],
                    "account_id": account,
                    "debit": debit,
                    "credit": credit,
                },
            )
    with cast.acting(*HEAD) as ctx:
        act(ctx, held, f"{key}:book", "set", "opening_set", "book")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, bank) == Decimal("1000.00")
        assert balance(ctx, owed) == Decimal("-1000.00")

    # the balances hold the day before: typed on the page it is refused, in words
    with (
        cast.acting(*ACCOUNTANT) as ctx,
        refused_saying("in the opening balances. Give a later day; if the balances"),
    ):
        make(
            ctx,
            held,
            f"{key}:early",
            "early",
            "journal",
            given={
                "posting_date": before.isoformat(),
                "description": "early",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {"account_id": rent, "debit": "50.00", "credit": ""},
                    {"account_id": bank, "debit": "", "credit": "50.00"},
                ]
            },
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, bank) == Decimal("1000.00"), "counted twice"

    # a journal of rent, booked, then repeated each month
    booked(cast, held, f"{key}:journal", "journal", day, ((rent, bank, "50.00"),))
    with cast.acting(*ACCOUNTANT) as ctx:
        act(
            ctx,
            held,
            f"{key}:repeat",
            "journal",
            "journal",
            "repeat",
            values={"every": "month", "until": ""},
        )
    assert _made(cast) == 1, "no draft made"
    assert _made(cast) == 0, "made twice"
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, rent) == Decimal("50.00"), "the draft is booked"
        assert ctx.db.scalar(select(func.count()).select_from(JournalEntry)) >= 3

    with cast.acting(*ACCOUNTANT) as ctx:
        held.ids["repeating"] = str(ctx.db.scalars(select(JournalRepeat.id)).one())
        act(ctx, held, f"{key}:stop", "repeating", "journal_repeat", "stop")
    with planted(repeats, "datetime", _Later):
        assert _made(cast) == 0, "stopped, and made"

    # taken up again from the same journal: nothing is made for the time it
    # stood still, and the next one comes
    with cast.acting(*ACCOUNTANT) as ctx:
        act(
            ctx,
            held,
            f"{key}:resume",
            "journal",
            "journal",
            "repeat",
            values={"every": "month", "until": ""},
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        kept = ctx.db.scalars(select(JournalRepeat)).one()
        assert not kept.stopped and kept.next_on >= ctx.now.date(), "not taken up"
    with planted(repeats, "datetime", _Later):
        assert _made(cast) >= 1, "resumed, none made"

    # a budget for the year, once
    with cast.acting(*ACCOUNTANT) as ctx:
        budget = {
            "fiscal_year_id": held.ids[f"books:year:{today.year}"],
            "account_id": rent,
            "dimension_value_id": "",
            "amount": "600.00",
        }
        make(ctx, held, f"{key}:budget", "budget", "budget", given=budget)
    # today this ends in ActionFailed: the create lets ConflictError out
    with cast.acting(*ACCOUNTANT) as ctx, pytest.raises(ActionRefused) as said:
        make(ctx, held, f"{key}:budget2", "twice", "budget", given=budget)
    assert said.value.word is not None
    assert said.value.word.default == "There is a budget for this already."

    # against what was booked: 600.00 for the year, 50.00 of it used
    with cast.acting(*ACCOUNTANT) as ctx:
        (line,) = budget_rows(ctx.db, TenantScope(ctx.tenant_id), until=today)
        figures = (line["budget"], line["amount"], line["left"])
        assert tuple(abs(x) for x in figures) == (600, 50, 550), line
