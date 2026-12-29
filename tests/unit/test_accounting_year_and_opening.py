"""D-613 and D-610: the year not closed is said and holds the lock; a document
left to the opening balance is not waited for. Made-up data."""

# ruff: noqa: F811 - the imported fixture is the argument

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_accounting import commands, kept, ledger, month_end
from dotmac_accounting.contracts import CreateFiscalPeriod
from dotmac_accounting.ledger_settings import OPENING_ACCOUNT, RETAINED_EARNINGS
from dotmac_accounting.models import FiscalYear
from dotmac_accounting.service import create_fiscal_period
from dotmac_kernel.booking import KeptOrder, Line
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.testing.stand_ins import stand_in

from tests.unit.test_accounting_kept_taken_back import _books
from tests.unit.test_accounting_service import _chart_and_period, db  # noqa: F401


def test_the_years_last_month_is_not_locked_before_the_closing(monkeypatch) -> None:
    month = SimpleNamespace(tenant_id=uuid4(), end_date=date(2026, 12, 31))
    monkeypatch.setattr(commands, "_db", lambda record: None)
    monkeypatch.setattr(month_end, "why_not", lambda db, record: None)
    monkeypatch.setattr(
        commands,
        "_unlocked_before_year_end",
        stand_in(commands._unlocked_before_year_end, lambda *a: None),
    )
    monkeypatch.setattr(
        month_end,
        "year_not_closed",
        stand_in(month_end.year_not_closed, lambda *a: "2026"),
    )
    assert "2026 is not closed" in commands._lock_stops(None, month)
    monkeypatch.setattr(
        month_end,
        "year_not_closed",
        stand_in(month_end.year_not_closed, lambda *a: None),
    )
    assert commands._lock_stops(None, month) is None


def test_a_document_is_left_to_the_opening_only_by_its_own_mark() -> None:
    asked = []

    def scalar(query):
        asked.append(query.compile().params)
        return None

    db = SimpleNamespace(scalar=scalar)
    assert not ledger.left_to_opening(db, uuid4(), "billing", uuid4())
    assert "odoc" in asked[0].values()
    assert BookingOrderSent.__tablename__ == "booking_orders_sent"


def test_d673_the_last_month_waits_for_the_earlier_ones(db) -> None:
    scope, _cash, _capital, august = _chart_and_period(db)
    july = create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            august.fiscal_year_id, 7, "July", date(2026, 7, 1), date(2026, 7, 31)
        ),
    )
    year = db.get(FiscalYear, august.fiscal_year_id)
    last = SimpleNamespace(
        tenant_id=scope.tenant_id,
        start_date=date(year.end_date.year, year.end_date.month, 1),
        end_date=year.end_date,
    )
    assert commands._unlocked_before_year_end(db, last) == july.name
    assert commands._unlocked_before_year_end(db, august) is None


def test_d672_an_opening_invoice_and_its_payment_in_one_press(
    db,
    monkeypatch,
) -> None:
    tenant, invoice, payment = uuid4(), uuid4(), uuid4()
    said = {"currency": "USD", "rate": "1500", "lines": []}
    orders = [
        KeptOrder(
            "billing",
            uuid4(),
            "posting",
            document,
            {**said, "day": day},
            entered_at=datetime(2027, 1, 6, tzinfo=UTC),
        )
        for document, day in ((invoice, "2026-12-20"), (payment, "2027-01-05"))
    ]
    found = []

    def book(db, **kwargs) -> str:
        found.append(ledger.left_to_opening(db, tenant, "billing", invoice))
        return "J-1"

    began = ledger.Began(date(2026, 12, 31), datetime(2027, 1, 7, tzinfo=UTC))
    monkeypatch.setattr(
        kept, "books_began", stand_in(kept.books_began, lambda *a: began)
    )
    monkeypatch.setattr(kept, "has_books", lambda: True)
    monkeypatch.setattr(
        kept, "kept_not_sent", stand_in(kept.kept_not_sent, lambda *a: orders)
    )
    monkeypatch.setattr(
        kept, "ended_before_sent", stand_in(kept.ended_before_sent, lambda *a: [])
    )
    monkeypatch.setattr(
        kept, "bound_ledger", lambda: SimpleNamespace(booked=lambda *a, **kw: None)
    )
    monkeypatch.setattr(kept, "own_ledger", lambda: SimpleNamespace(book=book))
    monkeypatch.setattr(
        commands, "books_nothing", stand_in(commands.books_nothing, lambda *a: True)
    )
    monkeypatch.setattr(
        kept, "_mark_booked_here", stand_in(kept._mark_booked_here, lambda *a: None)
    )
    monkeypatch.setattr(kept, "write_audit_event", lambda *a, **kw: None)
    ctx = SimpleNamespace(db=db, tenant_id=tenant, actor_id="user:a")
    done = kept.book_kept(ctx)
    assert (done["opening"], done["booked"], found) == (1, 1, [True])


def test_d674_income_from_before_the_books_goes_to_retained_earnings(
    db,
    monkeypatch,
) -> None:
    scope, cash_account, capital, income_account = _books(db, monkeypatch)
    cash, income, retained, against = (
        cash_account.id,
        income_account.id,
        uuid4(),
        capital.id,
    )
    names = {OPENING_ACCOUNT.key: against, RETAINED_EARNINGS.key: retained}
    monkeypatch.setattr(
        ledger, "named_account", lambda db, tenant, spec: names[spec.key]
    )
    lines = (
        Line(cash, debit=Decimal("0"), credit=Decimal("10")),
        Line(income, debit=Decimal("10")),
    )
    moved = ledger.onto_the_opening(db, scope.tenant_id, lines)
    assert [line.account_id for line in moved] == [cash, retained]
