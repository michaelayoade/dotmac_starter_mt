"""D-610, D-1021: "the paid invoice is in the opening balance" is checked, and
can be taken back. Made-up data only: USD 1,000 in the opening of 31 July at
1,500, paid on 5 August at 1,600, the invoice in truth at 1,550."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_accounting import book_again, models
from dotmac_accounting import ledger as port
from dotmac_accounting.contracts import NormalBalance
from dotmac_kernel.audit_columns import audit_covers
from dotmac_kernel.booking import Entry, LedgerRefusal, Line
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import BookingOrder
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import event, func, select

from tests.unit.test_accounting_kept_taken_back import _account
from tests.unit.test_accounting_service import _chart_and_period, db  # noqa: F401

OPENED = date(2026, 7, 31)
PAID = date(2026, 8, 5)


def _books(db, monkeypatch):
    """A receivable with USD 1,000 in the opening balance at 1,500, and a USD
    payment of it that was refused for want of the invoice."""
    scope, cash, capital, _period = _chart_and_period(db)
    category = db.get(models.Account, cash.id).category_id
    chart = SimpleNamespace(id=category)
    owed = _account(db, scope, "1200", chart, NormalBalance.DEBIT)
    gain = _account(db, scope, "7000", chart, NormalBalance.CREDIT)
    opened = models.OpeningSet(
        tenant_id=scope.tenant_id,
        account_set="all",
        as_of=OPENED,
        currency_code="USD",
        exchange_rate=Decimal("1500"),
        status="booked",
    )
    db.add(opened)
    db.flush()
    db.add(
        models.OpeningLine(
            tenant_id=scope.tenant_id,
            set_id=opened.id,
            account_id=owed.id,
            debit=Decimal("1000"),
            credit=Decimal("0"),
        )
    )
    db.flush()
    ledger = port.AccountingLedger()
    monkeypatch.setattr(
        port,
        "_functional_currency",
        stand_in(port._functional_currency, lambda *_: "NGN"),
    )
    monkeypatch.setattr(
        port, "named_account", stand_in(port.named_account, lambda *_: gain.id)
    )
    monkeypatch.setattr(book_again, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(book_again, "own_ledger", lambda: ledger)
    # the command itself is another test's: here only the word and the booking
    monkeypatch.setattr(
        book_again, "book_again", stand_in(book_again.book_again, lambda *a: None)
    )
    invoice, payment = uuid.uuid4(), uuid.uuid4()
    paying = Entry(
        PAID,
        "USD",
        (
            Line(cash.id, debit=Decimal("1000")),
            Line(
                owed.id,
                credit=Decimal("1000"),
                settles=("billing", "invoice", invoice),
            ),
        ),
        Decimal("1600"),
    )
    return SimpleNamespace(
        tenant=scope.tenant_id,
        ledger=ledger,
        cash=cash.id,
        owed=owed.id,
        gain=gain.id,
        capital=capital.id,
        invoice=invoice,
        payment=payment,
        paying=paying,
    )


def _refused(db, books, entry) -> str:
    books.ledger.not_booked(
        db,
        tenant_id=books.tenant,
        owner="billing",
        kind="payment",
        document_id=books.payment,
        entry=entry,
        reason="The document paid off is not in the books.",
        actor_id="user:a",
    )
    return str(
        db.scalar(
            select(models.RefusedBooking.id).where(
                models.RefusedBooking.document_id == str(books.payment)
            )
        )
    )


def _ctx(db, books):
    return SimpleNamespace(db=db, tenant_id=books.tenant, actor_id="user:a")


def _press(db, books, row, day="2026-07-20") -> None:
    values = {"invoice_day": day, "why": "in the July list"}
    book_again.paid_in_opening(_ctx(db, books), row, values)


def _book(db, books, kind, document, entry) -> None:
    books.ledger.book(
        db,
        tenant_id=books.tenant,
        owner="billing",
        kind=kind,
        document_id=document,
        entry=entry,
        actor_id="user:a",
    )


def _pay(db, books) -> None:
    _book(db, books, "payment", books.payment, books.paying)


def _invoice(db, books) -> None:
    entry = Entry(
        date(2026, 8, 6),
        "USD",
        (
            Line(books.owed, debit=Decimal("1000")),
            Line(books.capital, credit=Decimal("1000")),
        ),
        Decimal("1550"),
    )
    _book(db, books, "invoice", books.invoice, entry)


def _balance(db, account) -> Decimal:
    line = models.PostedLedgerLine
    return db.scalar(
        select(func.coalesce(func.sum(line.debit - line.credit), 0)).where(
            line.account_id == account
        )
    )


def _words(db) -> list[str]:
    word = models.OpeningWord
    return list(db.scalars(select(word.word).order_by(word.number)))


def _take_back(db, books, why="wrong invoice") -> None:
    row = db.scalar(select(models.OpeningWord).where(models.OpeningWord.number == 1))
    book_again.take_back_opening_word(_ctx(db, books), str(row.id), {"why": why})


def test_the_payment_books_at_the_opening_rate(db, monkeypatch) -> None:
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    assert _words(db) == ["said"]
    assert _balance(db, books.cash) == Decimal("1600000")
    assert _balance(db, books.owed) == Decimal("-1500000")
    assert _balance(db, books.gain) == Decimal("-100000")


def test_taken_back_the_difference_is_made_again_at_the_invoice_rate(
    db, monkeypatch
) -> None:
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    _invoice(db, books)
    _take_back(db, books)
    assert _words(db) == ["said", "taken back"]
    assert _balance(db, books.cash) == Decimal("1600000")
    # the invoice and its payment leave nothing; the gain is 1,600 less 1,550
    assert _balance(db, books.owed) == 0
    assert _balance(db, books.gain) == Decimal("-50000")
    with pytest.raises(ConflictError, match="already"):
        _take_back(db, books)


def test_a_booked_payment_waits_for_the_invoice_to_be_taken_back(
    db, monkeypatch
) -> None:
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    with pytest.raises(ConflictError, match="Book the invoice first"):
        _take_back(db, books)
    assert _words(db) == ["said"]
    assert _balance(db, books.gain) == Decimal("-100000")


def test_before_the_payment_is_booked_the_word_only_ends(db, monkeypatch) -> None:
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _take_back(db, books)
    assert _words(db) == ["said", "taken back"]
    assert not port.left_to_opening(db, books.tenant, "billing", books.invoice)


def test_refused_an_invoice_that_is_on_the_same_list(db, monkeypatch) -> None:
    books = _books(db, monkeypatch)
    row = _refused(db, books, books.paying)
    books.ledger.not_booked(
        db,
        tenant_id=books.tenant,
        owner="billing",
        kind="invoice",
        document_id=books.invoice,
        entry=books.paying,
        reason="No account is set.",
        actor_id="user:a",
    )
    with pytest.raises(ConflictError, match="Not booked yet"):
        _press(db, books, row)
    assert _words(db) == []


def test_refused_an_invoice_kept_here_to_be_booked(db, monkeypatch) -> None:
    books = _books(db, monkeypatch)
    row = _refused(db, books, books.paying)
    db.add(
        BookingOrder(
            tenant_id=books.tenant,
            owner="billing",
            kind="invoice",
            document_id=books.invoice,
            entry={},
            actor_ref="user:a",
        )
    )
    db.flush()
    with pytest.raises(ConflictError, match="Book what was kept"):
        _press(db, books, row)
    assert _words(db) == []


@pytest.mark.parametrize(
    ("paid", "invoiced", "said"),
    [
        (OPENED, "2026-07-20", "count it twice"),
        (date(2026, 7, 1), "2026-06-20", "count it twice"),
        (PAID, "2026-08-01", "after the opening day"),
    ],
    ids=["paid on the opening day", "paid before it", "invoiced after it"],
)
def test_refused_by_the_days(db, monkeypatch, paid, invoiced, said) -> None:
    books = _books(db, monkeypatch)
    entry = Entry(paid, "USD", books.paying.lines, Decimal("1600"))
    row = _refused(db, books, entry)
    with pytest.raises(ConflictError, match=said):
        _press(db, books, row, day=invoiced)
    assert _words(db) == []


def test_refused_an_opening_that_holds_another_account(db, monkeypatch) -> None:
    books = _books(db, monkeypatch)
    cash, paid_off = books.paying.lines
    other = Line(books.capital, credit=paid_off.credit, settles=paid_off.settles)
    row = _refused(db, books, Entry(PAID, "USD", (cash, other), Decimal("1600")))
    with pytest.raises(ConflictError, match="holds the account"):
        _press(db, books, row)
    assert _words(db) == []


@pytest.mark.parametrize("values", [{"why": "x"}, {"invoice_day": "2026-07-20"}])
def test_refused_without_the_date_or_the_reason(db, monkeypatch, values) -> None:
    books = _books(db, monkeypatch)
    row = _refused(db, books, books.paying)
    with pytest.raises(ConflictError, match="say why"):
        book_again.paid_in_opening(_ctx(db, books), row, values)
    assert _words(db) == []


def _taken_back(db, books) -> None:
    """What booking another application's taking back of the payment does beside
    its own entry."""
    port._take_back_difference(
        db,
        books.tenant,
        Entry(
            date(2026, 8, 7),
            "USD",
            (),
            Decimal("1600"),
            undoes=("billing", "payment", books.payment),
        ),
        day=date(2026, 8, 7),
        actor_id="user:a",
        now=datetime.now(UTC),
        token=None,
    )


def test_a_payment_that_never_had_a_difference_gets_none_once_taken_back(
    db, monkeypatch
) -> None:
    """D-1254: booked at the opening's own rate, so nothing stood to reverse."""
    books = _books(db, monkeypatch)
    books.paying = replace(books.paying, rate=Decimal("1500"))
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    _taken_back(db, books)
    _taken_back(db, books)  # a second part given back: still one mark
    marks = db.scalar(
        select(func.count())
        .select_from(models.OpeningUse)
        .where(models.OpeningUse.word_number == 0)
    )
    assert marks == 1
    _invoice(db, books)
    gain = _balance(db, books.gain)
    _take_back(db, books)
    assert _words(db) == ["said", "taken back"]
    assert _balance(db, books.gain) == gain


def test_taking_a_payment_back_takes_each_documents_turn_first(db, monkeypatch) -> None:
    """D-1296: two saves at once. The turn is taken before any mark is read or
    made, so a word taken back meanwhile is over or sees the mark."""
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    other = uuid.uuid4()
    first = db.scalar(select(models.OpeningUse))
    db.add(
        models.OpeningUse(
            tenant_id=books.tenant,
            owner="billing",
            document_id=str(other),
            word_number=1,
            payment_owner="billing",
            payment_kind="payment",
            payment_id=str(books.payment),
            entry=first.entry,
        )
    )
    db.flush()
    turns: list[tuple[str, uuid.UUID, int]] = []

    def turn(db, tenant_id, owner, document_id) -> None:
        marks = db.scalar(
            select(func.count())
            .select_from(models.OpeningUse)
            .where(models.OpeningUse.word_number == 0)
        )
        turns.append((owner, document_id, marks))

    monkeypatch.setattr(port, "opening_turn", turn)
    _taken_back(db, books)
    documents = sorted([books.invoice, other], key=str)
    assert turns == [("billing", one, 0) for one in documents]


def test_a_payment_another_document_took_back_gets_no_difference_again(
    db, monkeypatch
) -> None:
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    _pay(db, books)
    _invoice(db, books)
    # D-611: the payment's entry stands, its difference is reversed
    entry = models.JournalEntry
    payment = str(books.payment)
    (difference,) = db.scalars(
        select(entry).where(
            entry.source_document_id == payment,
            entry.source_version.startswith("settles:"),
        )
    )
    _taken_back(db, books)
    gain = _balance(db, books.gain)
    _take_back(db, books)
    assert _words(db) == ["said", "taken back"]
    assert _balance(db, books.gain) == gain
    assert difference.reversal_journal_id is not None


@pytest.mark.parametrize("taken", [False, True])
def test_a_word_with_nothing_to_make_leaves_the_second_its_difference(
    db, monkeypatch, taken
) -> None:
    """D-1209: one USD payment over two opening invoices on two accounts, the
    second account's opening at the payment's own rate."""
    books = _books(db, monkeypatch)
    scope = SimpleNamespace(tenant_id=books.tenant)
    chart = SimpleNamespace(id=db.get(models.Account, books.owed).category_id)
    second = _account(db, scope, "1210", chart, NormalBalance.DEBIT).id
    opened = models.OpeningSet(
        tenant_id=books.tenant,
        account_set="other",
        as_of=OPENED,
        currency_code="USD",
        exchange_rate=Decimal("1600"),
        status="booked",
    )
    db.add(opened)
    db.flush()
    db.add(
        models.OpeningLine(
            tenant_id=books.tenant,
            set_id=opened.id,
            account_id=second,
            debit=Decimal("500"),
            credit=Decimal("0"),
        )
    )
    db.flush()
    other = uuid.uuid4()
    paying = Entry(
        PAID,
        "USD",
        (
            Line(books.cash, debit=Decimal("1500")),
            Line(
                books.owed,
                credit=Decimal("1000"),
                settles=("billing", "invoice", books.invoice),
            ),
            Line(
                second,
                credit=Decimal("500"),
                settles=("billing", "invoice", other),
            ),
        ),
        Decimal("1600"),
    )
    _press(db, books, _refused(db, books, paying))
    _book(db, books, "payment", books.payment, paying)
    word = models.OpeningWord
    # the second invoice is booked only after the first word is taken back, so
    # the first time nothing is left to make again
    for document, account, amount, rate in (
        (books.invoice, books.owed, Decimal("1000"), Decimal("1600")),
        (other, second, Decimal("500"), Decimal("1550")),
    ):
        _book(
            db,
            books,
            "invoice",
            document,
            Entry(
                date(2026, 8, 6),
                "USD",
                (
                    Line(account, debit=amount),
                    Line(books.capital, credit=amount),
                ),
                rate,
            ),
        )
        if taken and document == other:
            # D-1254: taken back while no difference stands of it
            _taken_back(db, books)
            gain = _balance(db, books.gain)
        row = db.scalar(select(word).where(word.document_id == str(document)))
        book_again.take_back_opening_word(
            _ctx(db, books), str(row.id), {"why": "wrong invoice"}
        )

    if taken:
        assert _balance(db, books.gain) == gain  # nothing is made again
        return
    # each invoice and its payment leave nothing; 500 at 1,600 less 1,550
    assert _balance(db, books.owed) == 0
    assert _balance(db, second) == 0
    assert _balance(db, books.gain) == Decimal("-25000")


def test_every_table_a_booking_writes_is_covered_by_the_history(
    db, monkeypatch
) -> None:
    """D-1079: a press that shows its bookings first refuses any other table."""
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    written: set[type] = set()

    def note(session, *_) -> None:
        written.update(type(x) for x in session.new)

    event.listen(db, "before_flush", note)
    _pay(db, books)
    event.remove(db, "before_flush", note)
    ours = {x for x in written if x.__module__ == models.__name__}
    assert models.OpeningUse in ours
    assert ours <= set(port.AccountingLedger.writes)
    assert models.UnsettledPayment in port.AccountingLedger.writes
    assert all(audit_covers(x.__table__) for x in port.AccountingLedger.writes)


def test_a_word_taken_back_while_the_payment_waits_is_not_used(db, monkeypatch) -> None:
    """D-1080: the payment takes its turn, then reads the word."""
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    turns: list[tuple[str, uuid.UUID]] = []

    def turn(session, tenant_id, owner, document_id) -> None:
        turns.append((owner, document_id))
        if len(turns) == 1:
            _take_back(session, books)  # the other press was first

    monkeypatch.setattr(port, "opening_turn", turn)
    monkeypatch.setattr(book_again, "opening_turn", turn)
    with pytest.raises(LedgerRefusal, match="not in the books"):
        _pay(db, books)
    # before the journal, in the word taken back, and at the rate (D-1318)
    assert turns == [("billing", books.invoice)] * 3
    assert _words(db) == ["said", "taken back"]


def test_the_turns_come_before_the_journal_and_before_what_stands_is_read(
    db, monkeypatch
) -> None:
    """D-1318: booking a payment, and taking it back by its own application."""
    books = _books(db, monkeypatch)
    _press(db, books, _refused(db, books, books.paying))
    order: list[str] = []
    journal, standing = port.create_journal, port._standing

    def turn(*_) -> None:
        order.append("turn")

    def created(*args, **kwargs):
        order.append("journal")
        return journal(*args, **kwargs)

    def stands(*args):
        order.append("standing")
        return standing(*args)

    monkeypatch.setattr(port, "opening_turn", turn)
    monkeypatch.setattr(port, "create_journal", stand_in(port.create_journal, created))
    _pay(db, books)
    assert order[0] == "turn" and "journal" in order
    order.clear()
    monkeypatch.setattr(port, "_standing", stands)
    books.ledger.reverse(
        db,
        tenant_id=books.tenant,
        owner="billing",
        kind="payment",
        document_id=books.payment,
        day=date(2026, 8, 7),
        reason="bounced",
        actor_id="user:a",
    )
    assert order[:2] == ["turn", "standing"]
