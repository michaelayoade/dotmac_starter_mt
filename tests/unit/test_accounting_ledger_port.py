"""The ledger port: what bank, bills, invoices and salaries book through."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from dotmac_accounting import ledger as ledger_module
from dotmac_accounting import ledger as port
from dotmac_accounting import models
from dotmac_accounting.contracts import InvalidTransition, ReverseJournal
from dotmac_accounting.service import open_refusals, reverse_journal
from dotmac_kernel.booking import Entry, LedgerRefusal, Line
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import func, select

from tests.unit.test_accounting_service import NOW, _chart_and_period, db  # noqa: F401


@pytest.fixture(autouse=True)
def company_currency(monkeypatch) -> None:
    monkeypatch.setattr(
        port,
        "_functional_currency",
        stand_in(port._functional_currency, lambda *_: "NGN"),
    )


def _entry(cash, capital, amount="100", day=date(2026, 8, 19)) -> Entry:
    return Entry(
        day,
        "NGN",
        (
            Line(cash.id, debit=Decimal(amount)),
            Line(capital.id, credit=Decimal(amount)),
        ),
    )


def _document(scope, document_id):
    return {
        "tenant_id": scope.tenant_id,
        "owner": "payables",
        "kind": "bill",
        "document_id": document_id,
    }


def _count(db) -> int:
    return db.scalar(select(func.count()).select_from(models.JournalEntry))


def test_d71_one_entry_per_document_and_other_content_is_refused(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    first = ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    again = ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    assert first == again == ledger.booked(db, **document)
    with pytest.raises(LedgerRefusal, match="other content"):
        ledger.book(
            db, **document, entry=_entry(cash, capital, "101"), actor_id="user:a"
        )
    assert _count(db) == 1


def test_d258_d267_a_document_entry_is_not_reversed_from_the_journal(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    journal = db.scalar(select(models.JournalEntry))
    with pytest.raises(InvalidTransition, match="reverse it there"):
        reverse_journal(
            db,
            scope=scope,
            command=ReverseJournal(
                journal.id, "R-1", date(2026, 8, 20), "wrong", "approval", "user:b"
            ),
            idempotency_key="side",
            idempotency_expires_at=None,
            reversed_at=NOW,
        )
    assert ledger.booked(db, **document) == journal.number


def test_d211_a_reversal_is_never_dated_before_its_original(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    with pytest.raises(LedgerRefusal, match="before its original"):
        ledger.reverse(
            db,
            **document,
            day=date(2026, 8, 18),
            reason="wrong",
            actor_id="user:a",
        )


def test_f67_reversing_takes_back_exactly_this_documents_entry_once(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger = port.AccountingLedger()
    one, two = _document(scope, uuid.uuid4()), _document(scope, uuid.uuid4())
    ledger.book(db, **one, entry=_entry(cash, capital), actor_id="user:a")
    kept = ledger.book(db, **two, entry=_entry(cash, capital), actor_id="user:a")
    back = {"day": date(2026, 8, 20), "reason": "wrong", "actor_id": "user:a"}
    assert ledger.reverse(db, **one, **back) is not None
    assert ledger.reverse(db, **one, **back) is None
    assert ledger.booked(db, **one) is None
    assert ledger.booked(db, **two) == kept
    assert _count(db) == 3
    assert db.scalar(
        select(
            func.sum(models.PostedLedgerLine.debit)
            - func.sum(models.PostedLedgerLine.credit)
        )
    ) == Decimal(0)
    with pytest.raises(LedgerRefusal, match="Make the document again"):
        ledger.book(db, **one, entry=_entry(cash, capital), actor_id="user:a")


def test_nothing_is_booked_outside_an_open_month(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger = port.AccountingLedger()
    with pytest.raises(LedgerRefusal):
        ledger.book(
            db,
            **_document(scope, uuid.uuid4()),
            entry=_entry(cash, capital, day=date(2026, 9, 1)),
            actor_id="user:a",
        )


def test_a_refused_booking_is_kept_until_the_document_is_reversed(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    ledger.not_booked(
        db,
        **document,
        entry=_entry(cash, capital),
        reason="No account.",
        actor_id="user:a",
    )
    (kept,) = db.scalars(open_refusals(scope.tenant_id))
    assert (kept.reason, kept.amount) == ("No account.", Decimal("100"))
    ledger.reverse(db, **document, day=date(2026, 8, 20), reason="x", actor_id="u")
    assert db.scalars(open_refusals(scope.tenant_id)).all() == []


def test_another_currency_needs_its_rate_and_the_rate_is_content(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    plain = _entry(cash, capital)
    with pytest.raises(LedgerRefusal, match="needs its rate"):
        ledger.book(
            db, **document, entry=replace(plain, currency="USD"), actor_id="user:a"
        )
    dollars = replace(plain, currency="USD", rate=Decimal("1500"))
    first = ledger.book(db, **document, entry=dollars, actor_id="user:a")
    assert first == ledger.book(db, **document, entry=dollars, actor_id="user:a")
    with pytest.raises(LedgerRefusal, match="other content"):
        ledger.book(
            db,
            **document,
            entry=replace(dollars, rate=Decimal("1600")),
            actor_id="user:a",
        )


def test_d500_what_the_ledger_books_is_marked_once(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())

    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")

    (mark,) = db.scalars(select(BookingOrderSent)).all()
    assert (mark.owner, mark.order_id, mark.part) == (
        "payables",
        document["document_id"],
        "here",
    )


def test_d6_a_mark_somebody_else_wrote_meanwhile_does_not_refuse(
    db, monkeypatch
) -> None:
    scope, *_ = _chart_and_period(db)
    document_id = uuid.uuid4()
    ledger_module._mark_booked_here(db, scope.tenant_id, "payables", document_id)

    # the other save's mark is not seen by the look, only by the database
    with monkeypatch.context() as patched:
        patched.setattr(db, "scalar", lambda *a, **k: None)
        ledger_module._mark_booked_here(db, scope.tenant_id, "payables", document_id)

    (mark,) = db.scalars(select(BookingOrderSent)).all()
    assert mark.order_id == document_id
