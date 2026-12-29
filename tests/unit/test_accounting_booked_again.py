"""A total's entry taken out after a restore and booked again, as "book:n"
(MF01 step 1). Written new, not run."""

# ruff: noqa: F811 - the imported fixtures are the arguments
from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_accounting import commands, models, totals_restore
from dotmac_accounting import ledger as port
from dotmac_accounting.contracts import CreateJournal, JournalKind, SourceIdentity
from dotmac_accounting.service import create_journal, post_journal
from dotmac_kernel.booking import Entry, LedgerRefusal
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_ledger_port import (
    _document,
    _entry,
    company_currency,  # noqa: F401
)
from tests.unit.test_accounting_service import NOW, _chart_and_period, db  # noqa: F401

_DAY = date(2026, 8, 19)


def _versions(db) -> list[tuple[str, str]]:
    """(source version, status) of the entries booked for documents."""
    rows = db.scalars(
        select(models.JournalEntry)
        .where(models.JournalEntry.source_version.like("book:%"))
        .order_by(models.JournalEntry.source_version)
    )
    return [(one.source_version, one.status.value) for one in rows]


def _out(db, document, receipt):
    return port.take_out_total(
        db,
        **document,
        receipt=receipt,
        day=_DAY,
        reason="Taken out after a restore",
        actor_id="user:a",
    )


def _again(db, document, receipt, entry):
    return port.book_total_again(
        db, **document, receipt=receipt, entry=entry, actor_id="user:a"
    )


@pytest.fixture(autouse=True)
def asking(monkeypatch) -> None:
    """A person asks."""
    monkeypatch.setattr(
        port, "person_asking", stand_in(port.person_asking, lambda *_: "a")
    )


def _receipt(entry_n=1):
    return SimpleNamespace(entry_n=entry_n)


def test_gone_back_and_gone_ends_with_nothing_in_the_books(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    entry = _entry(cash, capital)
    receipt = _receipt()
    first = ledger.book(db, **document, entry=entry, actor_id="user:a")
    _out(db, document, receipt)
    assert receipt.entry_n == 0 and ledger.booked(db, **document) is None
    second = _again(db, document, receipt, entry)
    assert second != first and ledger.booked(db, **document) == second
    assert receipt.entry_n == 2
    assert _again(db, document, receipt, entry) == second  # the same press
    _out(db, document, receipt)
    assert receipt.entry_n == 0 and ledger.booked(db, **document) is None
    assert _versions(db) == [("book:1", "REVERSED"), ("book:2", "REVERSED")]


def test_no_ordinary_booking_brings_a_taken_out_total_back(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    entry = _entry(cash, capital)
    ledger.book(db, **document, entry=entry, actor_id="user:a")
    _out(db, document, _receipt())
    with pytest.raises(LedgerRefusal, match="taken back"):
        ledger.book(db, **document, entry=entry, actor_id="user:a")
    assert _versions(db) == [("book:1", "REVERSED")]


def test_only_a_reversed_entry_is_followed_by_the_next(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    entry, receipt = _entry(cash, capital), _receipt()
    with pytest.raises(ConflictError, match="Nothing of this document"):
        _again(db, document, receipt, entry)
    ledger.book(db, **document, entry=entry, actor_id="user:a")
    with pytest.raises(ConflictError, match="look again"):
        _again(db, document, receipt, entry)  # the first one stands
    receipt.entry_n = 2
    with pytest.raises(ConflictError, match="not in the books"):
        _out(db, document, receipt)
    assert _versions(db) == [("book:1", "POSTED")]


def test_no_job_takes_out_or_books_again(db, monkeypatch) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    document = _document(scope, uuid.uuid4())
    monkeypatch.setattr(
        port, "person_asking", stand_in(port.person_asking, lambda *_: None)
    )
    for door in (
        lambda: _out(db, document, _receipt()),
        lambda: _again(db, document, _receipt(), _entry(cash, capital)),
    ):
        with pytest.raises(ConflictError, match="a person only"):
            door()


def test_the_ledger_other_modules_reach_has_neither_door() -> None:
    reached = port.AccountingLedger()
    assert not hasattr(reached, "take_out_total")
    assert not hasattr(reached, "book_total_again")


def test_two_book_entries_of_a_document_never_stand(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    first = db.scalar(select(models.JournalEntry))
    source = SourceIdentity(
        first.source_owner,
        first.source_document_kind,
        first.source_document_id,
        "book:2",
        first.source_fingerprint,
    )
    tenant = TenantScope(scope.tenant_id)
    with pytest.raises(Exception, match=r"(?i)unique|constraint|already"):
        second = create_journal(
            db,
            scope=tenant,
            command=CreateJournal(
                number="SECOND-1",
                kind=JournalKind.STANDARD,
                entry_date=_DAY,
                posting_date=_DAY,
                currency_code="NGN",
                exchange_rate=first.exchange_rate,
                description="a second one",
                reference="x",
                source=source,
                lines=port._lines(db, scope.tenant_id, _entry(cash, capital)),
            ),
            idempotency_key="second:create",
            idempotency_expires_at=None,
            recorded_at=NOW,
        )
        post_journal(
            db,
            scope=tenant,
            journal_id=second.id,
            approval_reference="x",
            posted_by="user:a",
            idempotency_key="second:post",
            idempotency_expires_at=None,
            posted_at=NOW,
        )


def test_an_ordinary_request_says_what_it_said_before_the_number() -> None:
    tenant = uuid.uuid4()
    said = commands.DailyTotal("billing", Entry(_DAY, "NGN", ()), tenant, 4)
    assert "entry_n" not in asdict(said)
    assert commands._total_identity(said)["source_version"] == "book:1"


def test_no_ordinary_command_books_a_later_number(db) -> None:
    class Later(commands.DailyTotal):
        entry_n = 2

    later = Later("billing", Entry(_DAY, "NGN", ()), uuid.uuid4(), 4)
    with pytest.raises(ConflictError, match="Only the press"):
        commands._ledger_book(db, uuid.uuid4(), later, actor_id="user:a")


def test_an_empty_number_takes_nothing_out(db) -> None:
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    ledger.book(db, **document, entry=_entry(cash, capital), actor_id="user:a")
    with pytest.raises(ConflictError, match="A person has to look"):
        _out(db, document, _receipt(None))
    assert _versions(db) == [("book:1", "POSTED")]


def test_a_receipt_reads_only_its_own_entry(db, monkeypatch) -> None:
    """Two totals of one foreign document under one identity: the empty number
    is told by content, 0 is nothing, n is "book:n"."""
    scope, cash, capital, _ = _chart_and_period(db)
    ledger, document = port.AccountingLedger(), _document(scope, uuid.uuid4())
    booked, other = _entry(cash, capital), _entry(cash, capital, "160")
    number = ledger.book(db, **document, entry=booked, actor_id="user:a")

    def total(db, tenant_id, row):
        return SimpleNamespace(
            owner=document["owner"],
            document_kind=document["kind"],
            document_id=document["document_id"],
            document=("invoice", document["document_id"]),
            entry=row.entry,
        )

    monkeypatch.setattr(totals_restore, "_document", total)

    def own(entry, entry_n):
        row = SimpleNamespace(entry=entry, entry_n=entry_n, message={"lines": [1]})
        return totals_restore.own_entry(db, scope.tenant_id, row)

    found = [own(booked, None), own(booked, 1)]
    assert [one.number for one in found] == [number, number]
    assert own(other, None) is None
    assert (own(booked, 0), own(booked, 2)) == (None, None)


def test_a_receipt_that_cannot_be_read_stops_no_other_booking(monkeypatch) -> None:
    tenant = uuid.uuid4()
    value = commands.DailyTotal("billing", Entry(_DAY, "NGN", ()), tenant, 4)
    bad, good = (
        SimpleNamespace(id=uuid.uuid4(), message={}, replaced_by=None, bad=one)
        for one in (True, False)
    )

    def total(db, tenant_id, row):
        if row.bad:
            raise ValueError("an entry's sides are equal")
        return value

    monkeypatch.setattr(totals_restore, "_document", total)
    monkeypatch.setattr(totals_restore, "_bookable", lambda row: True)
    rows = SimpleNamespace(scalars=lambda query: [bad, good])
    assert totals_restore.receipts_of(rows, tenant, value) == [good.id]
