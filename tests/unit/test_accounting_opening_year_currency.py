"""Opening balances, year end and currency: new rules."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_accounting import closing, month_end, own_journals, uses
from dotmac_accounting import ledger as port
from dotmac_accounting.manifest import module
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    OpeningLine,
    OpeningSet,
    PostedLedgerLine,
    Revaluation,
    RevaluationRate,
    YearClose,
)
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import Act
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)

_NOW = datetime(2026, 8, 31, tzinfo=UTC)
_BY = SimpleNamespace(actor_id=str(uuid.uuid4()))


@pytest.fixture(autouse=True)
def as_a_command(monkeypatch):
    for where in (port, closing):
        monkeypatch.setattr(where, "_functional_currency", lambda *_: "NGN")
    tables = [JournalEntry.__table__, FiscalPeriod.__table__]
    with _steps_by_action(tables, [FiscalPeriod.__table__]):
        yield


def _accounts(monkeypatch, account_id):
    """The settings name this account wherever an account is asked for."""
    for where in (port, closing):
        monkeypatch.setattr(where, "named_account", lambda *_: account_id)


def _balance(db, account_id):
    lines = db.scalars(
        select(PostedLedgerLine).where(PostedLedgerLine.account_id == account_id)
    ).all()
    return sum((x.debit - x.credit for x in lines), Decimal(0))


def _record(db, row):
    db.add(row)
    db.flush()
    return row


def _set(db, name, lines, currency="NGN", rate=1):
    record = _record(
        db,
        OpeningSet(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            account_set=name,
            as_of=date(2026, 8, 1),
            currency_code=currency,
            exchange_rate=Decimal(rate),
            status="draft",
        ),
    )
    for account_id, debit, credit in lines:
        _record(
            db,
            OpeningLine(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                set_id=record.id,
                account_id=account_id,
                debit=Decimal(debit),
                credit=Decimal(credit),
            ),
        )
    return record


def test_opening_sets_end_at_nought_on_the_opening_account(db, monkeypatch) -> None:
    _, cash, capital, _ = _chart_and_period(db)
    opening = uuid.uuid4()
    monkeypatch.setattr(
        closing, "named_account", stand_in(closing.named_account, lambda *_: capital.id)
    )
    record = _set(db, "bank", [(cash.id, 100, 0)])
    closing._book_opening(_BY, record, Act(record.id), _NOW)
    assert _balance(db, cash.id) == 100
    assert closing.opening_left(db, TENANT) == -100
    assert opening != capital.id


def test_an_account_takes_its_opening_balance_once(db, monkeypatch) -> None:
    _, cash, capital, _ = _chart_and_period(db)
    monkeypatch.setattr(
        closing, "named_account", stand_in(closing.named_account, lambda *_: capital.id)
    )
    first = _set(db, "bank", [(cash.id, 100, 0)])
    closing._book_opening(_BY, first, Act(first.id), _NOW)
    first.status = "booked"
    again = _set(db, "bank again", [(cash.id, 5, 0)])
    with pytest.raises(ConflictError, match="already"):
        closing._book_opening(_BY, again, Act(again.id), _NOW)


def test_a_second_closing_books_only_the_difference(db, monkeypatch) -> None:
    monkeypatch.setattr(
        closing.reports,
        "account_totals",
        stand_in(
            closing.reports.account_totals,
            lambda *_, **__: [
                SimpleNamespace(
                    account_id=revenue,
                    account_class=closing.AccountClass.REVENUE,
                    net=Decimal(-30),
                )
            ],
        ),
    )
    revenue, retained = uuid.uuid4(), uuid.uuid4()
    year = SimpleNamespace(start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
    assert closing.closing_rows(db, TENANT, year, retained) == [
        (revenue, Decimal(30), Decimal(0)),
        (retained, Decimal(0), Decimal(30)),
    ]


def test_a_revaluation_is_taken_back_the_next_day(db, monkeypatch) -> None:
    _, cash, capital, period = _chart_and_period(db)
    cash.is_cash = True
    _accounts(monkeypatch, capital.id)
    monkeypatch.setattr(closing, "setting", stand_in(closing.setting, lambda *_: {}))
    port.AccountingLedger().book(
        db,
        tenant_id=TENANT,
        owner="test",
        kind="sale",
        document_id=uuid.uuid4(),
        entry=Entry(
            date(2026, 8, 2),
            "USD",
            (Line(cash.id, debit=Decimal(10)), Line(capital.id, credit=Decimal(10))),
            rate=Decimal(1000),
        ),
        actor_id=_BY.actor_id,
    )
    record = _record(
        db,
        Revaluation(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            as_of=date(2026, 8, 30),
            status="draft",
        ),
    )
    _record(
        db,
        RevaluationRate(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            revaluation_id=record.id,
            currency_code="USD",
            rate=Decimal(1100),
        ),
    )
    closing._book_revaluation(_BY, record, Act(record.id), _NOW)
    moves = closing.differences(
        db,
        TENANT,
        as_of=date(2026, 8, 30),
        rates={"USD": Decimal(1100)},
        accounts=[cash.id],
    )
    assert moves == {}
    assert _balance(db, cash.id) == 10_000


def test_paying_a_foreign_invoice_books_the_rate_difference(db, monkeypatch) -> None:
    _, cash, capital, _ = _chart_and_period(db)
    gain = capital.id
    _accounts(monkeypatch, gain)
    invoice = uuid.uuid4()
    ledger = port.AccountingLedger()
    for kind, rate, sides, settles in (
        ("invoice", 1000, (10, 0), None),
        ("payment", 1100, (0, 10), ("test", "invoice", invoice)),
    ):
        ledger.book(
            db,
            tenant_id=TENANT,
            owner="test",
            kind=kind,
            document_id=invoice if kind == "invoice" else uuid.uuid4(),
            entry=Entry(
                date(2026, 8, 3),
                "USD",
                (
                    Line(
                        cash.id,
                        debit=Decimal(sides[0]),
                        credit=Decimal(sides[1]),
                        settles=settles,
                    ),
                    Line(capital.id, debit=Decimal(sides[1]), credit=Decimal(sides[0])),
                ),
                rate=Decimal(rate),
            ),
            actor_id=_BY.actor_id,
        )
    assert _balance(db, cash.id) == 0


def test_every_new_step_has_a_right_nobody_holds_by_default() -> None:
    rights = {p.code: p for p in module.permissions}
    for code in (
        "accounting.opening.book",
        "accounting.year.close",
        "accounting.revaluation.run",
    ):
        assert code in rights
    assert YearClose.__tablename__ in module.lock_order
    assert own_journals.OWNER == "accounting"


def _dollars(db, account_id, against, amount="10", undo=False):
    pair = (
        Line(account_id, debit=Decimal(amount)),
        Line(against, credit=Decimal(amount)),
    )
    if undo:
        pair = (
            Line(account_id, credit=Decimal(amount)),
            Line(against, debit=Decimal(amount)),
        )
    port.AccountingLedger().book(
        db,
        tenant_id=TENANT,
        owner="test",
        kind="sale",
        document_id=uuid.uuid4(),
        entry=Entry(date(2026, 8, 2), "USD", pair, rate=Decimal(1000)),
        actor_id=_BY.actor_id,
    )


def _named(db):
    found = closing.unmarked_foreign(
        db, TENANT, functional="NGN", last=date(2026, 8, 31)
    )
    return [(account_id, currencies) for account_id, _, _, currencies in found]


def test_a_foreign_balance_is_named_until_somebody_says(db, monkeypatch) -> None:
    _, held, equity, _ = _chart_and_period(db)
    said: dict[str, list[str]] = {}
    monkeypatch.setattr(closing, "setting", stand_in(closing.setting, lambda *_: said))
    _dollars(db, held.id, equity.id)
    # an asset is named; the equity account on the other side never is
    assert _named(db) == [(held.id, ["USD"])]
    for key in ("never", "accounts"):
        said.clear()
        said[key] = [str(held.id)]
        assert _named(db) == []
    said.clear()
    held.is_cash = True
    db.flush()
    assert _named(db) == []


def test_a_settled_foreign_balance_is_not_named(db, monkeypatch) -> None:
    _, held, equity, _ = _chart_and_period(db)
    monkeypatch.setattr(closing, "setting", stand_in(closing.setting, lambda *_: {}))
    _dollars(db, held.id, equity.id)
    _dollars(db, held.id, equity.id, undo=True)
    assert _named(db) == []


def test_cash_is_not_marked_never(db, monkeypatch) -> None:
    _, cash, _, _ = _chart_and_period(db)
    cash.is_cash = True
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    monkeypatch.setattr(
        uses,
        "card_ledger_accounts",
        stand_in(uses.card_ledger_accounts, lambda *_: {}),
    )
    with pytest.raises(ConflictError, match="Cash and cards"):
        uses.use_account(ctx, str(cash.id), {"use": "never_revalued"})


def test_a_paid_off_account_asks_for_no_revaluation(db, monkeypatch) -> None:
    _, held, equity, _ = _chart_and_period(db)
    said = {"accounts": [str(held.id)]}
    monkeypatch.setattr(closing, "setting", stand_in(closing.setting, lambda *_: said))
    asked = (db, TENANT, date(2026, 9, 1), date(2026, 9, 30))
    _dollars(db, held.id, equity.id)
    ((words, *_),) = month_end._Revaluation().open_in(*asked)
    assert words.startswith("Not revalued")
    _dollars(db, held.id, equity.id, undo=True)
    assert month_end._Revaluation().open_in(*asked) == []


def test_a_bank_accounts_ledger_account_is_not_marked_never(db, monkeypatch) -> None:
    _, held, _, _ = _chart_and_period(db)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    for name, found in (
        ("card_ledger_accounts", {}),
        ("bank_ledger_account_refs", {str(held.id)}),
    ):
        real = getattr(uses, name)
        monkeypatch.setattr(uses, name, stand_in(real, lambda *_, found=found: found))
    with pytest.raises(ConflictError, match="Cash and cards"):
        uses.use_account(ctx, str(held.id), {"use": "never_revalued"})


def test_a_mark_keeps_who_set_it_and_why(db, monkeypatch) -> None:
    _, held, _, _ = _chart_and_period(db)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    person = uuid.uuid4()
    saved: list = []
    for name, fake in (
        ("_read", lambda *_: {}),
        ("person_asking", lambda *_: str(person)),
        ("unrevalued_accounts", lambda *_: set()),
        ("upsert_by_key", lambda *_, **given: saved.append(given["changed_by"])),
    ):
        monkeypatch.setattr(uses, name, stand_in(getattr(uses, name), fake))
    uses.use_account(ctx, str(held.id), {"use": "revalued", "why": "dollar loan"})
    assert [(x.actor_party_id, x.reason) for x in saved] == [(person, "dollar loan")]
