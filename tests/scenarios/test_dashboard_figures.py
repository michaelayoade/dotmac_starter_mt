"""The finance dashboard of a person who keeps the books: the journals waiting
are counted and listed, and somebody without its right gets no page.

The bookkeeper is a hired accountant, the manager a hired head of finance, and
the one refused a hired support agent. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_accounting.dashboard import FINANCE as PAGE
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace import dashboards

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.signed_in import signed_in


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J66")
@pytest.mark.journey("E73", part=True)
def test_the_dashboard_counts_the_journals_waiting(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    for name in ("draft", "sent"):
        with cast.acting("bookkeeper", "accountant") as ctx:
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
                        {"account_id": expense, "debit": "10.00", "credit": ""},
                        {"account_id": owed, "debit": "", "credit": "10.00"},
                    ]
                },
            )
    with cast.acting("bookkeeper", "accountant") as ctx:
        act(ctx, held, f"{key}:send", "sent", "journal", "send_in")

    with (
        cast.acting("manager", "head_of_finance") as ctx,
        signed_in(ctx, PAGE.address) as (request, tenant, party),
    ):
        answer = dashboards.get(request, PAGE, ctx.db, tenant, party)
        blocks = {block["key"]: block for block in answer.context["blocks"]}
        assert not [b for b in blocks.values() if b.get("failed")], blocks
        assert [c["value"] for c in blocks["drafts"]["data"]] == ["1"]
        assert len(blocks["to_approve"]["data"]["rows"]) == 1
        assert not blocks["to_post"]["data"]["rows"]

    with (
        cast.acting("support agent", "agent") as ctx,
        signed_in(ctx, PAGE.address) as (request, tenant, party),
    ):
        answer = dashboards.get(request, PAGE, ctx.db, tenant, party)
        assert getattr(answer, "status_code", 200) == 404
