"""A statement with a line nobody can answer: the reconciliation with a wrong
opening balance shows a difference and is not approved; it is turned down,
prepared again, and approved with the unanswered line carried as what is left.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking import commands
from dotmac_banking.contracts import (
    CashObservationInput,
    StatementLineDirection,
)
from dotmac_banking.matching import match_line
from dotmac_banking.models import BankStatement, BankStatementLine, Reconciliation
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import RECONCILER, SETUP, TREASURY
from tests.scenarios.selling import PRICE, money
from tests.scenarios.statement_file import statement_loaded


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E28")
def test_a_line_with_no_answer_and_a_difference(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    closing = str(Decimal(PRICE) + Decimal("25.00"))
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        ledger = open_account(ctx, held, "bank", "asset")
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger},
        )
    bank = UUID(held.ids["bank"])

    def line(number: int, amount: str | None, words: str) -> tuple:
        said = money() if amount is None else money(amount)
        return (today, f"L{number}-{held.run[:8]}", words, said.amount)

    with cast.staff("reconciler", RECONCILER) as ctx:
        commands.record_cash_observation(
            ctx,
            CashObservationInput(
                account_id=bank,
                effective_on=today,
                direction=StatementLineDirection.CREDIT,
                amount=money(),
                source_ref=f"walk:{held.run}",
                source_version="1",
                evidence_ref="walk",
                description="Money received",
            ),
            key=Key("message", f"{key}:moved"),
        )
    statement_loaded(
        cast,
        bank,
        f"S-{held.run[:8]}",
        [line(1, None, "Money received"), line(2, "25.00", "Nobody knows this one")],
        opening=money("0.00").amount,
        closing=money(closing).amount,
    )
    with cast.staff("reconciler", RECONCILER) as ctx:
        statement_id = ctx.db.scalars(
            select(BankStatement.id).where(BankStatement.account_id == bank)
        ).one()
        known = ctx.db.scalars(
            select(BankStatementLine.id).where(
                BankStatementLine.statement_id == statement_id,
                BankStatementLine.amount == Decimal(PRICE),
            )
        ).one()
        match_line(ctx, known)

    # a wrong opening balance: a difference, and no approval
    with cast.staff("reconciler", RECONCILER) as ctx:
        commands.prepare_reconciliation(
            ctx, statement_id, money("5.00"), key=Key("message", f"{key}:wrong")
        )

    def prepared() -> Reconciliation:
        return ctx.db.scalars(
            select(Reconciliation).where(
                Reconciliation.statement_id == statement_id,
                Reconciliation.status == "prepared",
            )
        ).one()

    with (
        pytest.raises(ConflictError, match="difference"),
        cast.staff("reconciler", RECONCILER) as ctx,
    ):
        carry_out(ctx, Reconciliation, "approve", prepared().id, key=f"{key}:no")
    with cast.staff("reconciler", RECONCILER) as ctx:
        carry_out(
            ctx,
            Reconciliation,
            "refuse",
            prepared().id,
            key=f"{key}:refuse",
            reason="The opening balance was wrong",
        )

    with cast.staff("reconciler", RECONCILER) as ctx:
        carry_out(ctx, BankStatement, "prepare", statement_id, key=f"{key}:again")
    with cast.staff("reconciler", RECONCILER) as ctx:
        carry_out(ctx, Reconciliation, "approve", prepared().id, key=f"{key}:yes")
    with cast.staff("reconciler", RECONCILER) as ctx:
        approved = ctx.db.scalars(
            select(Reconciliation).where(
                Reconciliation.statement_id == statement_id,
                Reconciliation.status == "approved",
            )
        ).one()
        assert approved.difference == 0
        assert (approved.total_lines, approved.matched_lines) == (2, 1)
        assert "bank_only" in str(approved.left_over), "the line is not carried"
