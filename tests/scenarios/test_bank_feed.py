"""A bank feed's line is held once: the same line received again, and a line an
imported statement already holds, add nothing. The account number is changed
with a reason. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from dotmac_banking import statement_feed
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_connector_mono.plugin import API_SECRET_KEY, MonoPollHandler
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, Missing, carry_out, gap, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import RECONCILER, SETUP, TREASURY


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E26", part=True)
def test_a_feed_line_is_held_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        cash = open_account(ctx, held, "bank", "asset")
    treasury = TREASURY | {"banking.account.change_number"}
    with cast.staff("treasury", treasury) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": cash}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    args = statement_feed.FeedLineArgs(
        account_id=UUID(held.ids["bank"]),
        transaction_id=held.run[:12],
        day=datetime.now(UTC).date(),
        direction="credit",
        amount=Decimal("40.00"),
        currency="NGN",
        bank_reference=f"REF-{held.run[:8]}",
    )
    #: the same line under another id of the feed, with the bank's same reference
    again = args.model_copy(update={"transaction_id": f"{held.run[:12]}-again"})
    for line in (args, args, again):
        with cast.staff("reconciler", RECONCILER) as ctx:
            statement_feed.take(ctx, line)
    with cast.staff("reconciler", RECONCILER) as ctx:
        lines = ctx.db.scalars(
            select(BankStatementLine.amount)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == args.account_id)
        ).all()
        assert lines == [Decimal("40.00")], lines
    with cast.staff("treasury", treasury) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "change_number",
            args.account_id,
            key=f"{key}:number",
            values={"new_number": "0000000001", "why": "Made-up change"},
        )
    raise Missing(
        "a bank feed, not fully played:\n"
        + gap(
            "connector-mono",
            "the provider's own call when lines arrive is not there: lines are "
            "read on a timer",
        )
    )


@pytest.mark.journey("E26", part=True)
def test_a_line_the_bank_delivers_late_is_held_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        cash = open_account(ctx, held, "bank", "asset")
    treasury = TREASURY | {"banking.account.change_number"}
    with cast.staff("treasury", treasury) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": cash}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)

    today = datetime.now(UTC).replace(hour=1, minute=0, second=0, microsecond=0)
    lines: list[dict[str, object]] = []

    def says(name: str, days_ago: int) -> None:
        lines.append(
            {
                "id": f"{held.run[:12]}-{name}",
                "amount": 4000,
                "type": "credit",
                "date": (today - timedelta(days=days_ago)).isoformat(),
            }
        )

    def respond(request: httpx.Request) -> httpx.Response:
        first = datetime.strptime(request.url.params["start"], "%d-%m-%Y").date()
        data = [
            x for x in lines if datetime.fromisoformat(str(x["date"])).date() >= first
        ]
        return httpx.Response(200, json={"data": data, "meta": {"next": None}})

    handler = MonoPollHandler(httpx.MockTransport(respond))
    config: dict[str, object] = {
        "account_id": "made_up_account",
        "currency": "NGN",
        "page_size": 100,
        "start_date": (today - timedelta(days=30)).strftime("%d-%m-%Y"),
    }

    def round_(cursor: str | None) -> str | None:
        events, after = handler.poll(
            cursor, config=config, secrets={API_SECRET_KEY: "made-up"}
        )
        for event in events:
            said = event.payload
            args = statement_feed.FeedLineArgs(
                account_id=UUID(held.ids["bank"]),
                transaction_id=str(said["provider_transaction_id"]),
                day=datetime.fromisoformat(str(said["occurred_at"])).date(),
                direction=str(said["direction"]),
                amount=Decimal(str(said["amount_minor"])).scaleb(-2),
                currency="NGN",
            )
            with cast.staff("reconciler", RECONCILER) as ctx:
                statement_feed.take(ctx, args)
        return after

    says("newer", 1)
    cursor = round_(None)
    says("late", 2)
    round_(round_(cursor))

    with cast.staff("reader", RECONCILER) as ctx:
        taken = ctx.db.scalars(
            select(BankStatementLine.external_ref)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == UUID(held.ids["bank"]))
        ).all()
        assert sorted(ref.rsplit("-", 1)[1] for ref in taken) == ["late", "newer"]
