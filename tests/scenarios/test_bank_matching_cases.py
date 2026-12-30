"""The matches that are not the plain one: one bank line made of two records,
chosen by their codes; a line matched by itself on its reference, as a payment
provider's money is, once a person has switched that on; and two lines that
look the same, held until a person says whether they are.

A hired accountant presses the lines' own buttons; money and statements are
recorded by the commands their pages press. Written new, not run.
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
from dotmac_banking.matching import (
    EXACT_MATCHING,
    candidates,
    suggestions_section,
)
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_kernel.commands import Key
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded

_CREDIT = StatementLineDirection.CREDIT


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
def test_split_reference_and_look_alike_lines(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    reference = f"PAY-{held.run[:8]}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "bank", "asset")
    with cast.acting("treasury", "head_of_finance") as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    bank = UUID(held.ids["bank"])

    def received(name: str, amount: str, said: str | None = None) -> None:
        with cast.acting("reconciler", "accountant") as ctx:
            commands.record_cash_observation(
                ctx,
                CashObservationInput(
                    account_id=bank,
                    effective_on=today,
                    direction=_CREDIT,
                    amount=money(amount),
                    source_ref=f"walk:{held.run}:{name}",
                    source_version="1",
                    evidence_ref="walk",
                    description="Money received",
                    reference=said,
                ),
                key=Key("message", f"{key}:{name}"),
            )

    def statement(name: str, opening: str, closing: str, *lines: tuple) -> None:
        statement_loaded(
            cast,
            bank,
            f"{name}-{held.run[:8]}",
            [
                (
                    today,
                    f"{name}-{number}-{held.run[:8]}",
                    words,
                    money(amount).amount,
                    said or "",
                )
                for number, (amount, words, said) in enumerate(lines, 1)
            ],
            opening=money(opening).amount,
            closing=money(closing).amount,
        )

    def line(name: str, number: int = 1) -> BankStatementLine:
        with cast.acting("reconciler", "accountant") as ctx:
            return ctx.db.scalars(
                select(BankStatementLine)
                .join(
                    BankStatement,
                    BankStatement.id == BankStatementLine.statement_id,
                )
                .where(
                    BankStatement.account_id == bank,
                    BankStatementLine.external_ref == f"{name}-{number}-{held.run[:8]}",
                )
            ).one()

    received("part-one", "30.00")
    received("part-two", "40.00")
    received("provider", "55.00", reference)
    statement(
        "first",
        "0.00",
        "137.00",
        ("70.00", "Two payments in one", None),
        ("55.00", "Provider money", reference),
        ("12.00", "Counter deposit", None),
    )

    # one line, two records: the person takes both by their codes
    split = line("first", 1)
    with cast.acting("reconciler", "accountant") as ctx:
        assert suggestions_section(ctx, str(split.statement_id), limit=20, offset=0), (
            "nothing is suggested"
        )
        found = candidates(ctx.db, ctx.tenant_id, ctx.db.merge(split))
        parts = [one for one in found if one.amount < split.amount]
        other = money("55.00").amount
        codes = ",".join(one.code for one in parts if one.amount != other)
        carry_out(
            ctx,
            BankStatementLine,
            "match",
            split.id,
            key=f"{key}:split",
            values={"codes": codes},
        )
    assert line("first", 1).is_matched, "the two records did not cover the line"

    # by the reference, by itself, only once switched on
    cast.run_job("banking", "banking.exact_matching")
    assert not line("first", 2).is_matched, "matched by itself while switched off"
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            EXACT_MATCHING.domain,
            EXACT_MATCHING.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    cast.run_job("banking", "banking.exact_matching")
    assert line("first", 2).is_matched, "the same amount and reference, not matched"

    # the same money twice, perhaps: held until a person says
    statement("again", "137.00", "149.00", ("12.00", "Counter deposit", None))
    statement("thrice", "149.00", "161.00", ("12.00", "Counter deposit", None))
    received("counter", "12.00")
    held_one, held_two = line("again"), line("thrice")
    assert held_one.check_state == "doubtful" == held_two.check_state
    # refused, whatever says so
    with (
        refused_saying("Perhaps the same line twice. Say it is not first."),
        cast.acting("reconciler", "accountant") as ctx,
    ):
        carry_out(ctx, BankStatementLine, "match", held_one.id, key=f"{key}:held")
    for who, row, action in (("not", held_one, "not_double"), ("is", held_two, "same")):
        with cast.acting("reconciler", "accountant") as ctx:
            carry_out(ctx, BankStatementLine, action, row.id, key=f"{key}:{who}")
    assert line("again").check_state not in ("doubtful", "double")
    assert line("thrice").check_state == "double"
