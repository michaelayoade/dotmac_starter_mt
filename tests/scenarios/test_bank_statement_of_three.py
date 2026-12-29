"""A statement of three lines, 107,500 in, 25,000 out and a charge of 50, is
loaded from a file and each line matched: once by a person's button, once by the
exact job. Every step is taken twice and counts once (D-2469). Written new, not
run.

Stood in for: what `statement_loaded` says, and the money itself, noted by the
command its owners give it to.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking import commands
from dotmac_banking.contracts import CashObservationInput, StatementLineDirection
from dotmac_banking.matching import EXACT_MATCHING
from dotmac_banking.models import (
    BankStatement,
    BankStatementLine,
    MatchAllocation,
    MatchDecision,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded

_IN, _OUT = StatementLineDirection.CREDIT, StatementLineDirection.DEBIT
#: what it is, which way, how much
LINES = (
    ("Customer payment", _IN, "107500.00"),
    ("Supplier paid", _OUT, "25000.00"),
    ("Bank charge", _OUT, "50.00"),
)
OPENING, CLOSING = Decimal("10000.00"), Decimal("92450.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
@pytest.mark.parametrize("by_itself", [False, True], ids=["by_hand", "by_the_job"])
def test_three_lines_are_loaded_and_each_matched_once(
    cast: Cast, by_itself: bool
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "bank", "asset")
    with cast.acting("treasury", "head_of_finance") as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    bank = UUID(held.ids["bank"])

    def reference(number: int) -> str:
        return f"R{number}-{held.run[:8]}"

    with cast.acting("reconciler", "accountant") as ctx:
        for number, (words, way, amount) in enumerate(LINES, 1):
            commands.record_cash_observation(
                ctx,
                CashObservationInput(
                    account_id=bank,
                    effective_on=today,
                    direction=way,
                    amount=money(amount),
                    source_ref=f"walk:{held.run}:{number}",
                    source_version="1",
                    evidence_ref="walk",
                    description=words,
                    reference=reference(number),
                ),
                key=Key("message", f"{key}:{number}"),
            )

    for again in (False, True):
        statement_loaded(
            cast,
            bank,
            f"S-{held.run[:8]}",
            [
                (
                    today,
                    f"L{number}-{held.run[:8]}",
                    words,
                    Decimal(amount) if way is _IN else -Decimal(amount),
                    reference(number),
                )
                for number, (words, way, amount) in enumerate(LINES, 1)
            ],
            opening=OPENING,
            closing=CLOSING,
            again=again,
        )

    def matched() -> list[tuple[str, bool]]:
        with cast.acting("reconciler", "accountant") as ctx:
            return [
                (str(amount), done)
                for amount, done in ctx.db.execute(
                    select(BankStatementLine.amount, BankStatementLine.is_matched)
                    .join(
                        BankStatement,
                        BankStatement.id == BankStatementLine.statement_id,
                    )
                    .where(BankStatement.account_id == bank)
                    .order_by(BankStatementLine.line_number)
                )
            ]

    # the same file twice: three lines, each with the amount and way of the file
    assert [Decimal(amount) for amount, _ in matched()] == [
        Decimal(amount) for _, _, amount in LINES
    ]
    with cast.acting("reconciler", "accountant") as ctx:
        statement = ctx.db.scalars(
            select(BankStatement).where(BankStatement.account_id == bank)
        ).one()
        assert (statement.currency_code, statement.closing_balance) == ("NGN", CLOSING)
        assert statement.total_credits == Decimal("107500.00")
        assert statement.total_debits == Decimal("25050.00")
        lines = list(
            ctx.db.scalars(
                select(BankStatementLine.id)
                .where(BankStatementLine.statement_id == statement.id)
                .order_by(BankStatementLine.line_number)
            )
        )

    if by_itself:
        cast.switch_on(EXACT_MATCHING)
        for _ in range(2):
            cast.run_job("banking", "banking.exact_matching")
    else:
        for line in lines:
            with cast.acting("reconciler", "accountant") as ctx:
                carry_out(ctx, BankStatementLine, "match", line, key=f"{key}:{line}")
            with (
                refused_saying("This line is matched already."),
                cast.acting("reconciler", "accountant") as ctx,
            ):
                carry_out(
                    ctx, BankStatementLine, "match", line, key=f"{key}:{line}:again"
                )
    assert all(done for _, done in matched()), matched()

    # one match a line, of the whole amount
    with cast.acting("reconciler", "accountant") as ctx:
        kept = ctx.db.execute(
            select(MatchDecision.statement_line_id, MatchAllocation.amount)
            .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
            .where(
                MatchDecision.statement_line_id.in_(lines),
                MatchDecision.status == "accepted",
            )
        ).all()
    assert sorted(tuple(one) for one in kept) == sorted(
        (line, Decimal(amount))
        for line, (_, _, amount) in zip(lines, LINES, strict=True)
    )
