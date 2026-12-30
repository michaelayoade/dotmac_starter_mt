"""A fee the bank took is booked from the statement line to its cost account.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP
from tests.scenarios.statement_file import statement_loaded
from tests.scenarios.test_transfer_proof import money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
@pytest.mark.journey("E29")
def test_a_bank_fee_is_booked(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        cash = open_account(ctx, held, "bank", "asset")
        fees = open_account(ctx, held, "fees", "cost")
    with cast.acting("treasury", "head_of_finance") as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": cash}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    # a rule that names the account for what its words are found in
    with cast.acting("finance", "head_of_finance") as ctx:
        make(
            ctx,
            held,
            f"{key}:rule",
            "rule",
            "booking_rule",
            given={
                "name": f"Card fee {held.run[:8]}",
                "words": f"Card fee {held.run[:8]}",
                "direction": "debit",
                "ledger_account_ref": fees,
            },
        )
    statement_loaded(
        cast,
        UUID(held.ids["bank"]),
        f"F-{held.run[:8]}",
        [
            (today, "FEE", "Account fee", -money("25.00").amount),
            (today, "CARD", f"Card fee {held.run[:8]}", -money("10.00").amount),
        ],
        opening=money("100.00").amount,
        closing=money("65.00").amount,
    )
    with cast.acting("finance", "head_of_finance") as ctx:
        fee, card = ctx.db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == UUID(held.ids["bank"]))
            .order_by(BankStatementLine.line_number)
        ).all()
        carry_out(
            ctx,
            BankStatementLine,
            "book_to_account",
            fee,
            key=f"{key}:fee",
            values={"ledger_account": fees},
        )
    with cast.acting("reconciler", "accountant") as ctx:
        carry_out(
            ctx,
            BankStatementLine,
            "book_by_rule",
            card,
            key=f"{key}:card",
            values={"rule": held.ids["rule"]},
        )
    with cast.acting("accounts", "accountant") as ctx:
        assert balance(ctx, fees) == Decimal("35.00")
        assert balance(ctx, cash) == Decimal("-35.00")
