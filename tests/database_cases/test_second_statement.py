"""More than one bank statement from a file, on a real database. Written, never
run. Each file goes the import page's road: sent, checked, imported; two at once
call what the import calls to save one.

Figures: August opens at 0, takes in 100.00 and pays 30.00, closes at 70.00;
September takes in 5.00 and closes at 75.00.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_banking.statement_import import STATEMENT_KIND
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import RowRejected, host
from dotmac_imports.kinds import ImportRecord, KindContext
from dotmac_imports.models import ImportRunRow
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, needs
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import RECONCILER, SETUP, TREASURY
from tests.scenarios.test_old_records_loaded import Loading

Rows = Sequence[dict[str, str]]


def _row(day: str, words: str, amount: str) -> dict[str, str]:
    return {"date": day, "description": words, "amount": amount}


AUGUST = (
    _row("2026-08-03", "Made-up receipt", "100.00"),
    _row("2026-08-20", "Made-up fee", "-30.00"),
)
SEPTEMBER = (_row("2026-09-02", "Made-up transfer", "5.00"),)


@dataclass
class Bank:
    cast: Cast
    clerk: Loading
    accounts: dict[str, str]

    def file(self, account: str, rows: Rows, opens: str, closes: str, **said: str):  # type: ignore[no-untyped-def]
        """One file sent and checked: its run and the page's three figures."""
        run = self.clerk.tried(
            STATEMENT_KIND.code,
            rows,
            account=self.accounts[account],
            opening_balance=opens,
            closing_balance=closes,
            **said,
        )
        return run, self.clerk.figures(run)

    def load(self, account: str, rows: Rows, opens: str, closes: str, **said: str):  # type: ignore[no-untyped-def]
        run, figures = self.file(account, rows, opens, closes, **said)
        assert figures == (len(rows), 0, 0), self.why(run)
        done = self.clerk.load(run)
        assert self.clerk.figures(done) == (len(rows), 0, 0), self.why(done)

    def why(self, run: UUID) -> set[str | None]:
        with self.cast.acting(*self.clerk.who) as ctx:
            return set(
                ctx.db.scalars(
                    select(ImportRunRow.error_message).where(ImportRunRow.run_id == run)
                )
            )

    def balances(self, account: str) -> list[tuple[Decimal | None, Decimal | None]]:
        """(opening, closing) of each statement held, by period."""
        with self.cast.staff("reconciler", RECONCILER) as ctx:
            return [
                (row.opening_balance, row.closing_balance)
                for row in ctx.db.scalars(
                    select(BankStatement)
                    .where(BankStatement.account_id == UUID(self.accounts[account]))
                    .order_by(BankStatement.period_start, BankStatement.period_end)
                )
            ]

    def lines(self, account: str) -> list[tuple[str, Decimal, str]]:
        """(way, amount, whether perhaps the same money twice) of every line."""
        with self.cast.staff("reconciler", RECONCILER) as ctx:
            return [
                (row.direction, row.amount, row.check_state)
                for row in ctx.db.scalars(
                    select(BankStatementLine)
                    .join(
                        BankStatement,
                        BankStatement.id == BankStatementLine.statement_id,
                    )
                    .where(BankStatement.account_id == UUID(self.accounts[account]))
                    .order_by(
                        BankStatementLine.transaction_date,
                        BankStatementLine.check_state,
                    )
                )
            ]


IN, OUT = ("credit", Decimal("100.00"), ""), ("debit", Decimal("30.00"), "")
FIVE = ("credit", Decimal("5.00"), "")
FIRST = (Decimal("0.00"), Decimal("70.00"))
SECOND = (Decimal("70.00"), Decimal("75.00"))


@pytest.fixture
def bank(cast: Cast, tmp_path: Path) -> Iterator[Bank]:
    needs("banking", "imports", "accounting")
    held = Held()
    key = f"case:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledgers = {n: open_account(ctx, held, n, "asset") for n in ("one", "two")}
    for name, ledger in ledgers.items():
        with cast.staff("treasury", TREASURY) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                f"bank {name}",
                "bank_account",
                given={"currency_code": "NGN", "cash_account_ref": ledger},
            )
    kept = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: kept):
        yield Bank(
            cast,
            Loading(cast, ("statement clerk", "accountant")),
            {name: held.ids[f"bank {name}"] for name in ledgers},
        )


def test_two_months_of_one_account_and_one_month_of_another(bank: Bank) -> None:
    """The database refused the second file of the company, whatever it was."""
    bank.load("one", AUGUST, "0", "70")
    bank.load("one", SEPTEMBER, "70", "75")
    bank.load("two", AUGUST, "0", "70")
    assert bank.balances("one") == [FIRST, SECOND]
    assert bank.lines("one") == [IN, OUT, FIVE]
    # the same lines in another account are other money
    assert (bank.balances("two"), bank.lines("two")) == ([FIRST], [IN, OUT])


def test_the_same_statement_again_adds_nothing(bank: Bank) -> None:
    bank.load("one", AUGUST, "0", "70", number="8")
    bank.load("one", SEPTEMBER, "70", "75", number="9")
    # the page says of each line that it is there; no file's name is asked
    _, figures = bank.file("one", AUGUST, "0", "70", number="8")
    assert figures == (0, 0, 2)
    # the bank exports its lines newest first the second time, without a number
    for said in ({"number": "8a"}, {}):
        run, figures = bank.file("one", AUGUST[::-1], "0", "70", **said)
        assert figures == (0, 2, 0)
        assert bank.why(run) == {
            "This statement is in already, under another number or period"
        }
    # and the number of one month is not another month's
    run, figures = bank.file("one", SEPTEMBER, "70", "75", number="8")
    assert (figures, bank.why(run)) == (
        (0, 1, 0),
        {"This statement number has other lines already"},
    )
    assert bank.balances("one") == [FIRST, SECOND]
    assert bank.lines("one") == [IN, OUT, FIVE]


def test_an_overlapping_period_marks_only_what_is_held(bank: Bank) -> None:
    bank.load("one", AUGUST, "0", "70")
    bank.load("one", (AUGUST[1], *SEPTEMBER), "100", "75")
    assert bank.lines("one") == [
        IN,
        OUT,
        (OUT[0], OUT[1], "doubtful"),
        FIVE,
    ]


def _saves(
    bank: Bank, rows: Rows, opens: str, closes: str, number: str
) -> Callable[[ListContext], object]:
    """What an import calls to save one statement, for a run of its own."""
    said = {
        "account": bank.accounts["one"],
        "number": number,
        "opening_balance": opens,
        "closing_balance": closes,
    }

    def work(ctx: ListContext) -> object:
        return STATEMENT_KIND.write(
            KindContext(
                db=ctx.db,
                tenant_id=ctx.tenant_id,
                actor_id=UUID(ctx.actor_id),
                run_id=uuid4(),
                destination=said["account"],
                sheet="",
                choices=said,
            ),
            ImportRecord(rows=tuple(rows), row_numbers=tuple(range(1, len(rows) + 1))),
        )

    return work


def _both(bank: Bank, one, two):  # type: ignore[no-untyped-def]
    return at_once(
        bank.cast,
        Press("reconciler", RECONCILER, one),
        Press("other reconciler", RECONCILER, two),
    )


def test_the_same_statement_twice_at_once_is_held_once(bank: Bank) -> None:
    same = _saves(bank, AUGUST, "0", "70", "8")
    again = _saves(bank, AUGUST, "0", "70", "8")
    first, second, waited = _both(bank, same, again)
    assert waited and first.error is None and second.error is None, second
    assert (bank.balances("one"), bank.lines("one")) == ([FIRST], [IN, OUT])


def test_under_two_numbers_at_once_one_is_refused(bank: Bank) -> None:
    first, second, waited = _both(
        bank,
        _saves(bank, AUGUST, "0", "70", "8"),
        _saves(bank, AUGUST, "0", "70", "8a"),
    )
    assert waited and first.error is None
    assert isinstance(second.error, RowRejected), second
    assert second.error.issue.code == "in_already"
    assert (bank.balances("one"), bank.lines("one")) == ([FIRST], [IN, OUT])


def test_two_months_at_once_are_both_held(bank: Bank) -> None:
    first, second, waited = _both(
        bank,
        _saves(bank, AUGUST, "0", "70", "8"),
        _saves(bank, SEPTEMBER, "70", "75", "9"),
    )
    assert waited and first.error is None and second.error is None, second
    assert bank.balances("one") == [FIRST, SECOND]
