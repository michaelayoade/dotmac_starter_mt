"""A payment total from Sub that pays an invoice not yet in the books waits for
it, and is booked by the next look once the invoice's total is in. Sub is a
stand-in, as in the daily total walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting.totals_flow import TotalArgs, book_total
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E11")
def test_a_payment_total_waits_for_its_invoice(cast: Cast) -> None:
    held = Held()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
    day = datetime.now(UTC).date().isoformat()
    invoices, payments = str(uuid4()), str(uuid4())

    def total(number: int, document: str, lines: list, **more: object) -> dict:
        return {
            "number": number,
            "owner": "billing",
            "document": ["daily_total", document],
            "members": ["one"],
            "day": day,
            "currency": "NGN",
            "lines": lines,
            **more,
        }

    charged = total(
        1,
        invoices,
        [
            ["role:receivable", "200.00", "0", [], []],
            ["role:revenue", "0", "200.00", [], [["revenue_class", "services"]]],
        ],
    )
    keys = [["source", "any"]]  # exactly one key chooses the account
    paid = total(
        2,
        payments,
        [
            ["role:cash", "200.00", "0", [], keys],
            ["role:receivable", "0", "200.00", [], []],
        ],
        settles=[[1, "billing", "daily_total", invoices]],
    )

    def look(content: dict, waiting: bool = False) -> None:
        with (
            job_run("accounting:book_daily_total"),
            tenant_session(cast.engine, cast.organisation) as db,
        ):
            book_total(
                db,
                TotalArgs(content=content, waiting=waiting),
                SimpleNamespace(tenant_id=cast.organisation),
            )

    reader = frozenset({"accounting.account.read"})
    look(paid)
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, held.ids["account:cash"]) == 0, "booked before its invoice"
    look(charged)
    look(paid, waiting=True)
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, held.ids["account:cash"]) == Decimal("200.00")
        assert balance(ctx, held.ids["account:receivable"]) == 0
