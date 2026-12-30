"""A bank statement and a customers' payments file, each taken in by the kind's
own write: what the import engine calls for every record of an applied file.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotmac_approvals.grants import KernelPeople
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_banking.statement_import import STATEMENT_KIND
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_billing.payment_import import PAYMENT_KIND
from dotmac_customers.models import CustomerAccount
from dotmac_expenses import cards
from dotmac_expenses.card_settings import CARD_RATE_ACCOUNT, CARD_WAITING_ACCOUNT
from dotmac_expenses.models import CardLine
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT
from dotmac_expenses.statement_import import STATEMENT_KIND as CARD_KIND
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import RowRejected, host, pages
from dotmac_imports.contracts import PromotionRefused
from dotmac_imports.kinds import ImportRecord, KindContext
from dotmac_imports.models import ImportRunRow
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.expense_walking import company
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import CARD_KEEPER, FINANCE, RECONCILER, SETUP, TREASURY
from tests.scenarios.test_old_records_loaded import CLERK, Loading


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _context(ctx, run_id: UUID, **choices: str) -> KindContext:
    return KindContext(
        db=ctx.db,
        tenant_id=ctx.tenant_id,
        actor_id=UUID(ctx.actor_id),
        run_id=run_id,
        destination=choices.get("account", ""),
        sheet="",
        choices=choices,
    )


def _record(**row: str) -> ImportRecord:
    return ImportRecord(rows=(row,), row_numbers=(1,))


@pytest.mark.journey("E27")
def test_a_bank_statement_file_is_taken_in(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        ledger = open_account(ctx, held, "filebank", "asset")
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger},
        )
    bank = held.ids["bank"]
    run = uuid4()
    choices = {"account": bank, "opening_balance": "0", "closing_balance": "100"}
    row = _record(date=today, money_in="100", description="Money received")
    # the same record handed over again is still one statement
    for _ in range(2):
        with cast.staff("reconciler", RECONCILER) as ctx:
            STATEMENT_KIND.write(_context(ctx, run, **choices), row)
    with cast.staff("reconciler", RECONCILER) as ctx:
        assert (
            ctx.db.scalar(
                select(func.count())
                .select_from(BankStatementLine)
                .join(
                    BankStatement,
                    BankStatement.id == BankStatementLine.statement_id,
                )
                .where(BankStatement.account_id == UUID(bank))
            )
            == 1
        )


@pytest.mark.journey("E27")
def test_a_payments_file_is_taken_in(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    reference = f"FILE-{held.run[:10]}"
    run = uuid4()
    with cast.staff("finance", FINANCE) as ctx:
        number = ctx.db.scalar(
            select(CustomerAccount.account_number)
            .join(BillingAccount, BillingAccount.customer_id == CustomerAccount.id)
            .where(BillingAccount.id == UUID(held.ids["account_of_customer"]))
        )
    row = _record(
        account_number=number,
        date=datetime.now(UTC).date().isoformat(),
        amount=str(TOTAL),
        reference=reference,
    )
    # one kobo part too many: said in the preview, refused when loaded (D-2480)
    longer = ImportRecord(
        rows=({**row.first, "amount": f"{TOTAL}9"},), row_numbers=(1,)
    )
    with cast.staff("finance", FINANCE) as ctx:
        assert not PAYMENT_KIND.check(_context(ctx, run), row)
        (issue,) = PAYMENT_KIND.check(_context(ctx, run), longer)
        assert (issue.code, "not an exact NGN amount" in issue.message) == (
            "amount",
            True,
        )
    with (
        pytest.raises(RowRejected, match="not an exact NGN amount"),
        cast.staff("finance", FINANCE) as ctx,
    ):
        PAYMENT_KIND.write(_context(ctx, run), longer)
    for _ in range(2):
        with cast.staff("finance", FINANCE) as ctx:
            PAYMENT_KIND.write(_context(ctx, run), row)
    with cast.staff("finance", FINANCE) as ctx:
        assert ctx.db.scalars(
            select(ConfirmedSettlement.amount).where(
                ConfirmedSettlement.source_settlement_key == reference
            )
        ).all() == [Decimal(TOTAL)]


@pytest.mark.journey("E27")
def test_one_wrong_row_stops_a_payments_file(cast: Cast, tmp_path: Path) -> None:
    """The file is sent, checked and imported on its own page. One amount has a
    decimal too many (D-2480): the row says so and the good one waits with it."""
    held = Held()
    invoiced(cast, held, f"walk:{held.run}", "postpaid")
    good, wrong = f"G-{held.run[:10]}", f"W-{held.run[:10]}"
    clerk = Loading(cast, CLERK)
    with cast.acting(*CLERK) as ctx:
        number = ctx.db.scalar(
            select(CustomerAccount.account_number)
            .join(BillingAccount, BillingAccount.customer_id == CustomerAccount.id)
            .where(BillingAccount.id == UUID(held.ids["account_of_customer"]))
        )

    def rows(second: str) -> list[dict[str, str]]:
        day = datetime.now(UTC).date().isoformat()
        return [
            {
                "account_number": number,
                "date": day,
                "amount": amount,
                "reference": reference,
            }
            for amount, reference in ((TOTAL, good), (second, wrong))
        ]

    def received() -> dict[str, Decimal]:
        with cast.acting(*CLERK) as ctx:
            found = ctx.db.execute(
                select(
                    ConfirmedSettlement.source_settlement_key,
                    ConfirmedSettlement.amount,
                ).where(ConfirmedSettlement.source_settlement_key.in_((good, wrong)))
            ).all()
        assert len(found) <= 2, found
        return dict(tuple(one) for one in found)

    code = PAYMENT_KIND.code
    kept = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: kept):
        bad = clerk.tried(code, rows("40000.009"))
        assert clerk.figures(bad) == (1, 1, 0)
        with cast.acting(*CLERK) as ctx:
            (said,) = ctx.db.execute(
                select(ImportRunRow.row_number, ImportRunRow.error_message).where(
                    ImportRunRow.run_id == bad,
                    ImportRunRow.error_message.is_not(None),
                )
            ).all()
        assert said.error_message == "not an exact NGN amount (2 decimal places)"
        with pytest.raises(PromotionRefused, match="failed row"):
            clerk.ask(pages.import_checked, bad)
        assert received() == {}, "a refused file saved something"

        clerk.load(clerk.tried(code, rows("40000.01")))
        both = {good: Decimal(TOTAL), wrong: Decimal("40000.01")}
        assert received() == both
        # the same file once more adds nothing
        assert clerk.figures(clerk.tried(code, rows("40000.01")))[0] == 0
        assert received() == both


def _why(cast: Cast, who: tuple[str, str], run_id: UUID) -> set[str | None]:
    """What the run's page says at its rows."""
    with cast.acting(*who) as ctx:
        return set(
            ctx.db.scalars(
                select(ImportRunRow.error_message).where(ImportRunRow.run_id == run_id)
            )
        )


@pytest.mark.journey("E27")
def test_one_wrong_row_stops_a_bank_statement(cast: Cast, tmp_path: Path) -> None:
    """On the import pages: half a kobo on one line (D-2482) stops the statement,
    which is one record; corrected it is held to the kobo, and once."""
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "linebank", "asset")
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    who = ("statement clerk", "accountant")
    clerk = Loading(cast, who)

    def tried(second: str) -> UUID:
        day = datetime.now(UTC).date().isoformat()
        return clerk.tried(
            STATEMENT_KIND.code,
            [
                {"date": day, "description": words, "money_in": amount}
                for words, amount in (("First", "100.00"), ("Second", second))
            ],
            account=held.ids["bank"],
            number=f"W-{held.run[:8]}",
            opening_balance="0",
            closing_balance="150.01",
        )

    def lines() -> list[Decimal]:
        with cast.acting(*who) as ctx:
            return list(
                ctx.db.scalars(
                    select(BankStatementLine.amount)
                    .join(
                        BankStatement,
                        BankStatement.id == BankStatementLine.statement_id,
                    )
                    .where(BankStatement.account_id == UUID(held.ids["bank"]))
                    .order_by(BankStatementLine.line_number)
                )
            )

    kept = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: kept):
        bad = tried("50.005")
        assert clerk.figures(bad) == (0, 2, 0)
        assert _why(cast, who, bad) == {"not an exact NGN amount (2 decimal places)"}
        with pytest.raises(PromotionRefused, match="failed row"):
            clerk.ask(pages.import_checked, bad)
        assert lines() == [], "a refused statement saved something"

        clerk.load(tried("50.01"))
        assert lines() == [Decimal("100.00"), Decimal("50.01")]
        # the same statement once more adds nothing
        assert clerk.figures(tried("50.01")) == (0, 0, 2)
        assert lines() == [Decimal("100.00"), Decimal("50.01")]


@pytest.mark.journey("E67")
def test_one_wrong_row_stops_a_card_statement(cast: Cast, tmp_path: Path) -> None:
    """A dollar card's file: a cent too fine, or what the bank charged in ours a
    kobo too fine (D-2483), is said when the file is checked."""
    at = company(
        cast,
        accounts={
            "card_waiting": "asset",
            "card_owed": "owed",
            "card_rate": "cost",
            "advances": "asset",
        },
        settings={
            "card_waiting": CARD_WAITING_ACCOUNT,
            "card_rate": CARD_RATE_ACCOUNT,
            "advances": ADVANCE_ACCOUNT,
        },
    )
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        card_id = cards.add_card(
            ctx.db,
            ctx.tenant_id,
            cards.NewCard(
                name=f"Filed card {at.held.run[:6]}",
                card_kind="pay_later",
                issuer="Bank",
                last_four="7777",
                currency_code="USD",
                starts_on=at.today,
                account_id=UUID(at.accounts["card_owed"]),
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
        ).id
        cards.hand_out(ctx, card_id, at.me, at.today)
    who = ("card clerk", "head_of_finance")
    clerk = Loading(cast, who)

    def tried(charged: str, ours: str) -> UUID:
        return clerk.tried(
            CARD_KIND.code,
            [
                {
                    "date": at.today.isoformat(),
                    "description": words,
                    "charged": dollars,
                    "home_amount": naira,
                }
                for words, dollars, naira in (
                    ("Hosting", "100.00", "150000.00"),
                    ("Software", charged, ours),
                )
            ],
            card=str(card_id),
        )

    def lines() -> list[tuple[Decimal, Decimal]]:
        with cast.acting(*who) as ctx:
            found = ctx.db.execute(
                select(CardLine.amount, CardLine.booked_amount)
                .where(CardLine.card_id == card_id)
                .order_by(CardLine.amount.desc())
            )
            return [(row.amount, row.booked_amount) for row in found]

    kept = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: kept):
        for charged, ours, code in (
            ("20.005", "30000.00", "USD"),
            ("20.01", "30000.005", "NGN"),
        ):
            bad = tried(charged, ours)
            assert clerk.figures(bad) == (0, 2, 0)
            assert _why(cast, who, bad) == {
                f"not an exact {code} amount (2 decimal places)"
            }
            with pytest.raises(PromotionRefused, match="failed row"):
                clerk.ask(pages.import_checked, bad)
        assert lines() == [], "a refused statement saved something"

        clerk.load(tried("20.01", "30000.01"))
        both = [
            (Decimal("100.00"), Decimal("150000.00")),
            (Decimal("20.01"), Decimal("30000.01")),
        ]
        assert lines() == both
        # the same statement once more is refused, and says so
        again = tried("20.01", "30000.01")
        assert clerk.figures(again) == (0, 2, 0)
        assert lines() == both
