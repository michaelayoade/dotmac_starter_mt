"""An account with postings moves by an ordinary journal from a day."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import ledger, models, move_account, service
from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    CreateFiscalPeriod,
    CreateFiscalYear,
    CreateJournal,
    JournalKind,
    JournalLineInput,
    NormalBalance,
    PeriodStatus,
    SourceIdentity,
)
from dotmac_kernel.commands import DONE
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select, update

from tests.unit.test_accounting_draft_void import NOW, TENANT, _draft, _setup
from tests.unit.test_accounting_maintenance import db as _db

TODAY = NOW.date()


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


def _post(db, scope, journal_id):
    service.post_journal(
        db,
        scope=scope,
        journal_id=journal_id,
        posted_by="user:p",
        idempotency_key=f"post:{journal_id}",
        idempotency_expires_at=None,
        posted_at=NOW,
    )


@pytest.fixture
def world(db, monkeypatch):
    """10 posted from capital into account 1100, which is to move."""
    scope, _cash, capital = _setup(db)
    old = service.create_account(
        db,
        scope=scope,
        command=CreateAccount(
            "1100",
            "Deposits",
            db.get(models.Account, _cash.id).category_id,
            AccountKind.POSTING,
            NormalBalance.DEBIT,
        ),
    )
    _post(db, scope, _draft(db, scope, old, capital).id)
    held: dict[str, tuple[str, bool]] = {}
    monkeypatch.setattr(move_account, "company_day", lambda *a: TODAY)
    monkeypatch.setattr(
        move_account,
        "held_accounts",
        stand_in(move_account.held_accounts, lambda *_: dict(held)),
    )
    monkeypatch.setattr(
        move_account,
        "module_accounts",
        stand_in(move_account.module_accounts, lambda *_: frozenset()),
    )
    monkeypatch.setattr(
        move_account, "_used", stand_in(move_account._used, lambda *_: False)
    )
    monkeypatch.setattr(
        move_account,
        "_functional_currency",
        stand_in(move_account._functional_currency, lambda *_: "NGN"),
    )
    monkeypatch.setattr(move_account, "confirm_worked", lambda *a: None)

    def carry_out(ctx, model, code, record_id, *, key):
        _post(ctx.db, scope, record_id)
        return SimpleNamespace(outcome=DONE)

    monkeypatch.setattr(move_account, "carry_out", carry_out)
    ctx = SimpleNamespace(
        db=db,
        tenant_id=TENANT,
        now=NOW,
        key=str(uuid4()),
        actor_id=str(uuid4()),
        can=lambda right: True,
    )
    return SimpleNamespace(scope=scope, old=old, capital=capital, ctx=ctx, held=held)


def _move(world, **said):
    values = {"new_code": "1150", "day": TODAY, **said}
    move_account.move(world.ctx, str(world.old.id), values)


def _balance(db, account_id) -> Decimal:
    rows = db.scalars(
        select(models.PostedLedgerLine).where(
            models.PostedLedgerLine.account_id == account_id
        )
    )
    return sum((row.debit - row.credit for row in rows), Decimal(0))


def test_the_journal_takes_from_the_old_and_gives_the_new(db, world) -> None:
    shown = move_account._works(
        world.ctx, str(world.old.id), {"new_code": "1150", "day": TODAY}
    )
    assert [row[1:] for row in shown.rows] == [("0.00", "10.00"), ("10.00", "0.00")]

    _move(world)

    new = db.scalar(select(models.Account).where(models.Account.code == "1150"))
    assert _balance(db, world.old.id) == 0
    assert _balance(db, new.id) == Decimal(10)
    assert db.get(models.Account, world.old.id).is_active is False


def test_a_closed_month_does_not_change(db, world) -> None:
    september = service.create_fiscal_period(
        db,
        scope=world.scope,
        command=CreateFiscalPeriod(
            db.scalar(select(models.FiscalYear.id)),
            9,
            "September",
            date(2026, 9, 1),
            date(2026, 9, 30),
        ),
    )
    service.open_period(
        db,
        scope=world.scope,
        period_id=september.id,
        actor_ref="user:c",
        occurred_at=NOW,
    )
    db.execute(
        update(models.FiscalPeriod)
        .where(models.FiscalPeriod.id != september.id)
        .values(status=PeriodStatus.SOFT_CLOSED)
    )
    db.expire_all()
    before = set(
        db.scalars(
            select(models.PostedLedgerLine.id).where(
                models.PostedLedgerLine.posting_date <= date(2026, 8, 31)
            )
        )
    )
    world.ctx.now = NOW + timedelta(days=20)
    # a day in the closed month is refused by posting itself
    with pytest.raises(ActionRefused):
        with db.begin_nested():
            _move(world, day=date(2026, 8, 31))

    _move(world, day=date(2026, 9, 1))

    after = set(
        db.scalars(
            select(models.PostedLedgerLine.id).where(
                models.PostedLedgerLine.posting_date <= date(2026, 8, 31)
            )
        )
    )
    assert after == before


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ({"day": TODAY + timedelta(days=1)}, "not after today"),
        ({"day": TODAY - timedelta(days=1)}, "after that day"),
        ({"new_code": "1100"}, "new account's code"),
        ({"new_code": "3000"}, "same group"),
    ],
)
def test_a_move_is_refused(world, said, why) -> None:
    with pytest.raises(ActionRefused) as caught:
        _move(world, **said)
    assert why in caught.value.word.default


def test_on_a_day_the_opening_balances_hold_it_is_refused(world, monkeypatch) -> None:
    """D-2535: said before anything is worked out, as its journal would be refused."""
    began = ledger.Began(TODAY, NOW)
    monkeypatch.setattr(
        ledger, "books_began", stand_in(ledger.books_began, lambda *_: began)
    )
    with pytest.raises(ActionRefused) as caught:
        _move(world)
    assert "in the opening balances. Give a later day." in caught.value.word.default
    began = ledger.Began(TODAY - timedelta(days=1), NOW)
    _move(world)
    assert _balance(world.ctx.db, world.old.id) == 0


def test_an_account_a_bank_books_on_is_refused(world) -> None:
    world.held[str(world.old.id)] = ("the bank account Main", True)
    with pytest.raises(ActionRefused) as caught:
        _move(world)
    assert "bank account" in caught.value.word.default


def test_who_may_not_post_moves_nothing(world) -> None:
    world.ctx.can = lambda right: right != "accounting.journal.post"
    with pytest.raises(ActionRefused) as caught:
        _move(world)
    assert "may not post" in caught.value.word.default


def _last_year(db, scope, spent, capital):
    """December 2025, open, with 12 spent on ``spent``."""
    year = service.create_fiscal_year(
        db,
        scope=scope,
        command=CreateFiscalYear(
            "fy25", "FY 2025", date(2025, 1, 1), date(2025, 12, 31)
        ),
    )
    month = service.create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            year.id, 12, "December", date(2025, 12, 1), date(2025, 12, 31)
        ),
    )
    service.open_period(
        db, scope=scope, period_id=month.id, actor_ref="user:c", occurred_at=NOW
    )
    _book(db, scope, "OLD-1", spent, capital, date(2025, 12, 10), 12)


def _book(db, scope, number, debit, credit, day, amount):
    journal = service.create_journal(
        db,
        scope=scope,
        command=CreateJournal(
            number=number,
            kind=JournalKind.STANDARD,
            entry_date=day,
            posting_date=day,
            currency_code="NGN",
            exchange_rate=Decimal("1"),
            description=number,
            source=SourceIdentity(
                "erp.manual", "manual_journal", number, "1", "b" * 64
            ),
            lines=(
                JournalLineInput(debit.id, debit=Decimal(amount)),
                JournalLineInput(credit.id, credit=Decimal(amount)),
            ),
        ),
        idempotency_key=f"create:{number}",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    _post(db, scope, journal.id)


def _spending(db, world):
    category = service.create_account_category(
        db,
        scope=world.scope,
        command=CreateAccountCategory("x", "Spending", AccountClass.EXPENSE),
    )
    spent = service.create_account(
        db,
        scope=world.scope,
        command=CreateAccount(
            "6100", "Rent", category.id, AccountKind.POSTING, NormalBalance.DEBIT
        ),
    )
    _last_year(db, world.scope, spent, world.capital)
    _book(db, world.scope, "NEW-1", spent, world.capital, TODAY, 5)
    world.old = spent
    return spent


def test_spending_of_a_year_not_closed_is_not_moved(db, world) -> None:
    _spending(db, world)
    with pytest.raises(ActionRefused) as caught:
        _move(world, new_code="6150")
    assert "Close last year first" in caught.value.word.default


def test_after_the_close_only_this_years_spending_moves(db, world) -> None:
    spent = _spending(db, world)
    # what a year close books: last year's balance off the account
    _book(db, world.scope, "CLOSE-1", world.capital, spent, date(2025, 12, 31), 12)

    _move(world, new_code="6150")

    new = db.scalar(select(models.Account).where(models.Account.code == "6150"))
    assert _balance(db, new.id) == Decimal(5)
    assert _balance(db, spent.id) == 0
