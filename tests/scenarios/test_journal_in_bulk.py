"""Two journals are sent in and approved together, posted, and one is reversed.
The accountant makes and posts them; the head of finance approves and reverses.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E2")
def test_journals_go_through_together(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    for name, amount in (("first", "40.00"), ("second_one", "60.00")):
        with cast.acting(*ACCOUNTANT) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "journal",
                given={
                    "posting_date": today,
                    "description": name,
                    "currency_code": "NGN",
                },
                lines={
                    "journal_line": [
                        {"account_id": expense, "debit": amount, "credit": ""},
                        {"account_id": owed, "debit": "", "credit": amount},
                    ]
                },
            )
    both = [held.ids["first"], held.ids["second_one"]]

    def together(who: tuple[str, str], action: str) -> None:
        spec = kind("journal").kind.declared.spec
        seal = held.run.encode()
        with cast.acting(*who) as ctx:
            shown = preview_bulk(ctx, spec, action, both, key=seal)
            assert not shown.skipped and not shown.refused, (shown.skipped, action)
        with cast.acting(*who) as ctx:
            run_bulk(ctx, spec, shown.token, key=seal)

    def states() -> list[str]:
        with cast.acting(*ACCOUNTANT) as ctx:
            return [
                str(ctx.db.get(JournalEntry, UUID(one), populate_existing=True).status)
                for one in both
            ]

    together(ACCOUNTANT, "send_in")
    together(HEAD, "approve")
    assert states() == ["APPROVED", "APPROVED"], states()
    together(ACCOUNTANT, "post_many")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, expense) == 100, "not booked"
    with cast.acting(*HEAD) as ctx:
        carry_out(
            ctx,
            JournalEntry,
            "reverse",
            UUID(both[0]),
            key=f"{key}:reverse",
            reason="Booked twice",
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, expense) == 60, "the reversal is not in the books"
