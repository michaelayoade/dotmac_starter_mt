"""A bank statement comes in from a file: an accountant chooses it on the new
import page, the check passes, it is saved and its lines are held on the account;
the same file again adds nothing. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.statement_file import statement_loaded


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
def test_a_statement_file_is_read(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "bank", "asset")
    with cast.acting("treasury", "head_of_finance") as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    account = UUID(held.ids["bank"])
    today = datetime.now(UTC).date()

    def lines() -> int:
        with cast.acting("treasury", "head_of_finance") as ctx:
            return ctx.db.scalar(
                select(func.count())
                .select_from(BankStatementLine)
                .join(
                    BankStatement,
                    BankStatement.id == BankStatementLine.statement_id,
                )
                .where(BankStatement.account_id == account)
            )

    def applied(again: bool = False) -> None:
        statement_loaded(
            cast,
            account,
            f"E27-{held.run[:8]}",
            [(today, f"E27-{held.run[:8]}:1", "Made-up receipt", Decimal("40.00"))],
            opening=Decimal("0"),
            closing=Decimal("40.00"),
            again=again,
        )

    applied()
    assert lines() == 1
    applied(again=True)
    assert lines() == 1, "the same statement was taken twice"
