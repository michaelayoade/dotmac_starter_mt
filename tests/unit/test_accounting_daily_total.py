"""Another application's day, booked by role: once, and only as mapped."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from dotmac_accounting import commands, roles
from dotmac_accounting import ledger as port
from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    NormalBalance,
    NotFound,
)
from dotmac_accounting.manifest import BOOKS_POINT, module
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    JournalLine,
    UnsettledPayment,
)
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_settings import (
    AT_ISSUE,
    HOLD,
    NEXT_OPEN_PERIOD,
    ON_SETTLEMENT,
    OUTPUT_TAX_TIMING,
    timing_rows_to_value,
)
from dotmac_accounting.service import (
    _tenant_lock,
    create_account,
    create_account_category,
)
from dotmac_accounting.totals_flow import module_with_totals
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import Entry, LedgerRefusal, Line
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_service import _chart_and_period, db  # noqa: F401

_TAX = (("tax_code_id", "t"), ("document_issued_on", "2026-08-19"))


def _role(name: str, classes: str, keyed: bool = False, phase: str = "") -> dict:
    data: dict = {"role": name, "allowed_classes": [classes]}
    if keyed:
        data["mapping_keys"] = ["tax_code_id"]
        data["required_keys"] = ["document_issued_on"]
        data["tax_phase"] = phase
    return data


_CATALOGUE = RoleCatalogue.from_data(
    {
        "owner": "sub",
        "version": "1",
        "roles": [
            _role("receivable", "ASSET"),
            _role("capital", "EQUITY"),
            _role("tax_waiting", "LIABILITY", True, "deferred"),
            _role("tax_due", "LIABILITY", True, "due"),
        ],
    }
)


@pytest.fixture(autouse=True)
def as_a_command(monkeypatch):
    monkeypatch.setattr(
        port,
        "_functional_currency",
        stand_in(port._functional_currency, lambda *_: "NGN"),
    )
    tables = [JournalEntry.__table__, FiscalPeriod.__table__]
    with _steps_by_action(tables, [FiscalPeriod.__table__]):
        yield


def _company(db, monkeypatch, *, timing: str = AT_ISSUE):
    scope, cash, capital, period = _chart_and_period(db)
    liabilities = create_account_category(
        db,
        scope=scope,
        command=CreateAccountCategory("liab", "Owed", AccountClass.LIABILITY),
    )
    waiting, due = (
        create_account(
            db,
            scope=scope,
            command=CreateAccount(
                code=code,
                name=code,
                category_id=liabilities.id,
                kind=AccountKind.POSTING,
                normal_balance=NormalBalance.CREDIT,
            ),
        )
        for code in ("2100", "2110")
    )
    rules = {
        "receivable": str(cash.id),
        "capital": str(capital.id),
        "tax_waiting": {"tax_code_id": {"t": str(waiting.id)}},
        "tax_due": {"tax_code_id": {"t": str(due.id)}},
    }

    def said(_db, spec, **_):
        if spec is OUTPUT_TAX_TIMING:
            return timing_rows_to_value([(date(2000, 1, 1), timing)])
        return rules

    monkeypatch.setattr(roles, "resolve_strict", said)
    catalogues = RoleCatalogueRegistry()
    catalogues.register(_CATALOGUE)
    return scope, cash, capital, port.AccountingLedger(catalogues), rules


def _total(amount: str = "100", *extra: Line, **more) -> Entry:
    lines = (
        Line(role="receivable", debit=Decimal(amount)),
        Line(role="capital", credit=Decimal(amount)),
        *extra,
    )
    return Entry(date(2026, 8, 19), "NGN", lines, **more)


def _message(scope, document_id=None) -> dict:
    return {
        "tenant_id": scope.tenant_id,
        "owner": "sub",
        "kind": "daily_total",
        "document_id": document_id or uuid.uuid4(),
    }


def _lines(db) -> list[JournalLine]:
    return list(db.scalars(select(JournalLine)))


def test_once_the_same_again_and_other_content_refused(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    message = _message(scope)
    first = ledger.book(db, **message, entry=_total(), actor_id="job:x")
    assert first == ledger.book(db, **message, entry=_total(), actor_id="job:x")
    with pytest.raises(LedgerRefusal, match="other content"):
        ledger.book(db, **message, entry=_total("101"), actor_id="job:x")
    assert len(_lines(db)) == 2


def test_a_role_without_a_usable_account_is_refused(db, monkeypatch) -> None:
    scope, cash, _, ledger, rules = _company(db, monkeypatch)
    rules.pop("receivable")
    with pytest.raises(LedgerRefusal, match="No account is set"):
        ledger.book(db, **_message(scope), entry=_total(), actor_id="job:x")
    rules["receivable"] = rules["capital"]
    with pytest.raises(LedgerRefusal, match="can't be used"):
        ledger.book(db, **_message(scope), entry=_total(), actor_id="job:x")
    rules["receivable"] = str(cash.id)
    cash.is_active = False
    db.flush()
    with pytest.raises(LedgerRefusal):
        ledger.book(db, **_message(scope), entry=_total(), actor_id="job:x")


def test_another_currency_is_booked_at_its_rate(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    entry = Entry(date(2026, 8, 19), "USD", _total().lines, rate=Decimal("1500"))
    ledger.book(db, **_message(scope), entry=entry, actor_id="job:x")
    journal = db.scalars(select(JournalEntry)).one()
    assert journal.total_debit_functional == Decimal("150000")


@pytest.mark.parametrize(("timing", "count"), [(AT_ISSUE, 2), (ON_SETTLEMENT, 4)])
def test_tax_waits_for_payment_only_where_said(db, monkeypatch, timing, count) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch, timing=timing)
    pair = (
        Line(role="tax_waiting", debit=Decimal("7"), keys=_TAX),
        Line(role="tax_due", credit=Decimal("7"), keys=_TAX),
    )
    ledger.book(db, **_message(scope), entry=_total("100", *pair), actor_id="job:x")
    assert len(_lines(db)) == count


@pytest.mark.parametrize(
    ("status", "policy", "moves"),
    [
        ("SOFT_CLOSED", HOLD, False),
        ("SOFT_CLOSED", NEXT_OPEN_PERIOD, True),
        ("LOCKED", HOLD, True),
    ],
)
def test_a_closed_month_waits_or_moves(db, monkeypatch, status, policy, moves) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    august = db.scalars(select(FiscalPeriod)).one()
    september = FiscalPeriod(
        tenant_id=scope.tenant_id,
        fiscal_year_id=august.fiscal_year_id,
        period_number=9,
        name="September",
        start_date=date(2026, 9, 1),
        end_date=date(2026, 9, 30),
        status="OPEN",
    )
    august.status = status
    db.add(september)
    db.flush()
    monkeypatch.setattr(commands, "resolve_strict", lambda *a, **k: policy)
    day = commands._posting_day(db, scope.tenant_id, date(2026, 8, 19))
    assert day == (date(2026, 9, 1) if moves else date(2026, 8, 19))
    if moves:
        ledger.book(
            db, **_message(scope), entry=_total(), actor_id="j", posting_day=day
        )
        journal = db.scalars(select(JournalEntry)).one()
        assert (journal.entry_date, journal.posting_date) == (date(2026, 8, 19), day)


def test_the_tenant_lock_checks_the_tenant(db) -> None:
    """Configuration takes this lock."""
    scope, *_ = _chart_and_period(db)
    _tenant_lock(db, scope.tenant_id)
    with pytest.raises(NotFound):
        _tenant_lock(db, uuid.UUID(int=12345))


def test_a_total_is_booked_only_with_its_own_right() -> None:
    assert commands.TOTAL.permission == "accounting.total.book"
    declared = {item.code: item for item in module.permissions}
    assert "accounting.total.book" in declared
    assert not commands.TOTAL.permission.startswith("accounting.journal.")


def test_a_foreign_document_taken_back_is_no_money_paid(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    billed = _message(scope)
    day, rate = date(2026, 8, 19), Decimal("1500")
    invoice = Entry(day, "USD", _total().lines, rate=rate)
    ledger.book(db, **billed, entry=invoice, actor_id="job:x")
    back = (
        Line(role="receivable", credit=Decimal(100)),
        Line(role="capital", debit=Decimal(100)),
    )
    of = ("sub", "daily_total", billed["document_id"])
    taken = Entry(day, "USD", back, rate=rate, undoes=of)
    ledger.book(db, **_message(scope), entry=taken, actor_id="job:x")
    assert not db.scalars(select(UnsettledPayment)).all()
    # money that names no document is still listed
    paid = Entry(day, "USD", back, rate=rate)
    ledger.book(db, **_message(scope), entry=paid, actor_id="job:x")
    assert db.scalars(select(UnsettledPayment)).one().amount == Decimal(100)


def test_a_total_of_billing_books_by_the_contracts_roles(db, monkeypatch) -> None:
    """The books without Billing and without Assets: the roles come from what
    the totals give, and a sold asset takes the account set under "Use for"."""
    scope, cash, _, _, _ = _company(db, monkeypatch)
    income = create_account_category(
        db,
        scope=scope,
        command=CreateAccountCategory("rev", "Income", AccountClass.REVENUE),
    )
    sales, sold = (
        create_account(
            db,
            scope=scope,
            command=CreateAccount(
                code=code,
                name=code,
                category_id=category,
                kind=AccountKind.POSTING,
                normal_balance=balance,
            ),
        )
        for code, category, balance in (
            ("4000", income.id, NormalBalance.CREDIT),
            ("1500", cash.category_id, NormalBalance.DEBIT),
        )
    )
    rules = {
        "receivable": str(cash.id),
        "revenue": {"revenue_class": {"*": str(sales.id)}},
        "asset_sale": str(sales.id),
    }

    def said(_db, spec, **_):
        if spec is OUTPUT_TAX_TIMING:
            return timing_rows_to_value([(date(2000, 1, 1), AT_ISSUE)])
        return rules

    monkeypatch.setattr(roles, "resolve_strict", said)
    monkeypatch.setattr(
        roles, "role_account", stand_in(roles.role_account, lambda *_: None)
    )
    catalogues = RoleCatalogueRegistry()
    for given in module_with_totals.contributions:
        if given.point == BOOKS_POINT:
            catalogues.register(RoleCatalogue.from_data(given.entry.target()))
    ledger = port.AccountingLedger(catalogues)
    entry = Entry(
        date(2026, 8, 19),
        "NGN",
        (
            Line(role="receivable", debit=Decimal("150")),
            Line(
                role="revenue",
                credit=Decimal("100"),
                keys=(("revenue_class", "internet"),),
            ),
            Line(role="asset_sale", credit=Decimal("50")),
        ),
    )
    message = {**_message(scope), "owner": "billing"}
    with pytest.raises(LedgerRefusal, match="can't be used"):  # never income
        ledger.book(db, **message, entry=entry, actor_id="job:x")
    rules["asset_sale"] = str(sold.id)
    ledger.book(db, **message, entry=entry, actor_id="job:x")
    assert sorted(line.account_id for line in _lines(db)) == sorted(
        (cash.id, sales.id, sold.id)
    )
