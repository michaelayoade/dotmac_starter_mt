"""A bank statement matched and reconciled: the money is recorded as moved, the
statement comes in, the line is matched, the reconciliation prepared and
approved. One person; a second only where the company switches it on.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_banking import commands
from dotmac_banking.contracts import (
    CashObservationInput,
    StatementLineDirection,
)
from dotmac_banking.models import (
    BankStatement,
    BankStatementLine,
    MatchDecision,
    Reconciliation,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded

#: The super administrator, who holds every right.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27", "E28")
def test_a_statement_is_matched_and_reconciled(cast: Cast) -> None:
    _walk(cast, second=False)


def _walk(cast: Cast, second: bool) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        ledger = open_account(ctx, held, f"bank{int(second)}", "asset")
        upsert_by_key(
            ctx.db,
            commands.SECOND_PERSON.domain,
            commands.SECOND_PERSON.key,
            "true" if second else "false",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("treasury", "head_of_finance") as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger},
        )
    bank = UUID(held.ids["bank"])

    # with a second person needed the administrator, who may also approve,
    # prepares: then their own approval is what is refused
    preparer = BOSS if second else ("reconciler", "accountant")
    with cast.acting("reconciler", "accountant") as ctx:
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
        [(today, f"L-{held.run[:8]}", "Money received", money().amount)],
        opening=money("0.00").amount,
        closing=money().amount,
    )
    with cast.acting("reconciler", "accountant") as ctx:
        statement = ctx.db.scalars(
            select(BankStatement).where(BankStatement.account_id == bank)
        ).one()
        line = ctx.db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.statement_id == statement.id
            )
        ).one()
        line_id = line.id
        # the page's own "Match" button, by the road a person's press takes
        carry_out(ctx, BankStatementLine, "match", line_id, key=f"{key}:match")
        ctx.db.refresh(line)
        assert line.is_matched, "the clear answer was not taken"
        statement_id = statement.id
    # pressed again: refused, and still the one match
    with cast.acting("reconciler", "accountant") as ctx:
        # a key of its own: the first one is answered as that press was
        with refused_saying("This line is matched already."):
            carry_out(ctx, BankStatementLine, "match", line_id, key=f"{key}:again")
    with cast.acting("reconciler", "accountant") as ctx:
        assert (
            ctx.db.scalar(
                select(func.count())
                .select_from(MatchDecision)
                .where(MatchDecision.statement_line_id == line_id)
            )
            == 1
        )
    with cast.acting(*preparer) as ctx:
        carry_out(ctx, BankStatement, "prepare", statement_id, key=f"{key}:prepare")

    def approve(who: tuple[str, str], suffix: str = "") -> None:
        with cast.acting(*who) as ctx:
            found = ctx.db.scalars(
                select(Reconciliation).where(
                    Reconciliation.statement_id == statement_id
                )
            ).one()
            carry_out(
                ctx,
                Reconciliation,
                "approve",
                found.id,
                key=f"{key}:approve{suffix}",
            )

    if second:
        # the module's refusal
        with pytest.raises(ConflictError, match=r"Somebody else must approve it\."):
            approve(BOSS, ":own")
        approve(("approver", "head_of_finance"))
    else:
        approve(("approver", "head_of_finance"))

    with cast.acting("reconciler", "accountant") as ctx:
        found = ctx.db.scalars(
            select(Reconciliation).where(Reconciliation.statement_id == statement_id)
        ).one()
        assert str(found.status) == "approved"
