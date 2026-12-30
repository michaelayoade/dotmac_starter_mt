"""Two bills of one supplier are put on one payment together, then approved and paid.
The supplier, the bills and the payment by hired people. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import ACCOUNTANT, open_account, open_books
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP
from tests.scenarios.supplying import CLERK, new_supplier, pay_by_two_heads


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E24")
def test_two_bills_are_paid_together(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        bank = open_account(ctx, held, "bank", "asset")
    supplier = new_supplier(cast, held, f"{key}:supplier")
    for name in ("first", "other"):
        with cast.acting(*CLERK) as ctx:
            line = {
                "billed": "1",
                "unit_price": "100.00",
                "tax": "",
                "expense_account": cost,
            }
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "supplier_bill",
                given={"supplier": supplier, "liability_account": owed},
                lines={"supplier_bill_line": [line]},
            )
        with cast.acting(*ACCOUNTANT) as ctx:
            act(ctx, held, f"{key}:{name}:book", name, "supplier_bill", "book")
    bills = [held.ids["first"], held.ids["other"]]
    spec = kind("supplier_bill").kind.declared.spec
    today = cast_day()
    with cast.acting(*CLERK) as ctx:
        shown = preview_bulk(
            ctx,
            spec,
            "pay_these",
            bills,
            key=held.run.encode(),
            values={
                "value_date": today,
                "paid_from": "Made-up bank",
                "paid_from_account": bank,
            },
        )
        assert not shown.skipped and not shown.refused, shown.skipped
    with cast.acting(*CLERK) as ctx:
        run_bulk(ctx, spec, shown.token, key=held.run.encode())
    with cast.acting(*CLERK) as ctx:
        sheet = ctx.db.scalars(select(kind("supplier_payment").model.id)).one()
        held.ids["payment"] = str(sheet)
    pay_by_two_heads(cast, held, f"{key}:payment")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, owed) == 0, "a bill is still owed"
        assert balance(ctx, bank) == Decimal("-200.00")


def cast_day() -> str:
    return datetime.now(UTC).date().isoformat()
