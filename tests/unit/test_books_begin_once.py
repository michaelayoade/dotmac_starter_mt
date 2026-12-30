"""D-2506: the books begin the day after their first set of opening balances.
Made-up data; written, not yet run."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_accounting import (
    closing,
    commands,
    hand_journals,
    kept,
    ledger,
    repeats,
)
from dotmac_accounting.manifest import module
from dotmac_accounting.models import (
    JournalEntry,
    JournalRepeat,
    OpeningSet,
    OpeningWord,
    RunStatus,
    metadata_table,
)
from dotmac_accounting.own_journals import named_account
from dotmac_kernel import booking
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import Entry, KeptOrder, Line
from dotmac_kernel.commands import run_together
from dotmac_kernel.doctype_resource import FileRefusal
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from dotmac_kernel.record_numbers import give_one
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_opening_year_currency import _BY, _set
from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)

_new: Callable[..., OpeningSet] = _set
BOOKED = datetime(2026, 8, 20, 9, 0, tzinfo=UTC)
#: The day ``_set`` gives every set.
OPENED = date(2026, 8, 1)


@pytest.fixture(autouse=True)
def as_a_command(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for where in (ledger, closing):
        monkeypatch.setattr(
            where,
            "_functional_currency",
            stand_in(where._functional_currency, lambda *_: "NGN"),
        )
    months = metadata_table("fiscal_periods")
    with _steps_by_action([metadata_table("journal_entries"), months], [months]):
        yield


@pytest.fixture
def chart(db: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    _, cash, capital, month = _chart_and_period(db)
    monkeypatch.setattr(
        closing, "named_account", stand_in(named_account, lambda *_: capital.id)
    )
    return SimpleNamespace(cash=cash, capital=capital, month=month)


def _opened(db: Any, account_id: uuid.UUID, name: str, at: datetime) -> OpeningSet:
    record = _new(db, name, [(account_id, 100, 0)])
    closing._book_opening(_BY, record, Act(record.id), at)
    record.status = RunStatus.BOOKED
    db.flush()
    return record


def test_the_first_set_booked_says_it_also_once_it_is_taken_back(
    db: Any, chart: SimpleNamespace
) -> None:
    assert ledger.books_began(db, TENANT) is None
    first = _opened(db, chart.cash.id, "bank", BOOKED)
    began = ledger.Began(OPENED, BOOKED)
    assert ledger.books_began(db, TENANT) == began
    closing._reverse_opening(
        _BY, first, Act(first.id, "made up", OPENED), BOOKED + timedelta(hours=1)
    )
    first.status = RunStatus.REVERSED
    db.flush()
    assert ledger.books_began(db, TENANT) == began
    _opened(db, chart.cash.id, "bank again", BOOKED + timedelta(hours=2))
    assert ledger.books_began(db, TENANT) == began
    assert ledger.books_began(db, uuid.uuid4()) is None


def test_a_set_is_taken_back_on_its_own_day_only(
    db: Any, chart: SimpleNamespace
) -> None:
    first = _opened(db, chart.cash.id, "bank", BOOKED)
    with pytest.raises(ConflictError, match="own day: 1 August 2026"):
        closing._reverse_opening(
            _BY, first, Act(first.id, "made up", date(2026, 8, 5)), BOOKED
        )


def test_a_later_set_of_another_day_is_refused(db: Any, chart: SimpleNamespace) -> None:
    _opened(db, chart.cash.id, "bank", BOOKED)
    other = _new(db, "other", [(chart.capital.id, 1, 0)])
    other.as_of = date(2026, 8, 9)
    with pytest.raises(ConflictError) as refused:
        closing._book_opening(_BY, other, Act(other.id), BOOKED)
    assert str(refused.value) == (
        "The books begin on 2 August 2026: opening balances are those of "
        '1 August 2026. To move the day, take back every set first: "bank" stands.'
    )


def test_a_word_that_stands_keeps_the_day(db: Any, chart: SimpleNamespace) -> None:
    """D-2559: also a word of a person, until it is taken back."""
    first = _opened(db, chart.cash.id, "bank", BOOKED)
    closing._reverse_opening(_BY, first, Act(first.id, "made up", OPENED), BOOKED)
    first.status = RunStatus.REVERSED
    document = str(uuid.uuid4())

    def word(number: int, said: str) -> None:
        db.add(
            OpeningWord(
                tenant_id=TENANT,
                owner="billing",
                document_kind="invoice",
                document_id=document,
                number=number,
                word=said,
                invoice_day=OPENED,
                currency_code="NGN",
                reason="made up",
                actor_ref="made up",
                said_at=BOOKED,
            )
        )
        db.flush()

    word(1, "said")
    other = _new(db, "other", [(chart.cash.id, 1, 0)])
    other.as_of = date(2026, 8, 9)
    with pytest.raises(ConflictError, match=f"The day stays: .* {document} was said"):
        closing._book_opening(_BY, other, Act(other.id), BOOKED)
    word(2, "taken back")
    closing._book_opening(_BY, other, Act(other.id), BOOKED + timedelta(hours=1))
    began = ledger.Began(other.as_of, BOOKED + timedelta(hours=1))
    assert ledger.books_began(db, TENANT) == began


@pytest.mark.parametrize(
    ("day", "posted", "stops"),
    [
        (date(2026, 8, 1), None, True),
        # dated before, posted later: it is still one of before the books
        (date(2026, 7, 30), date(2026, 8, 3), True),
        (date(2026, 8, 2), None, False),
    ],
)
def test_the_first_set_is_refused_over_entries(
    db: Any,
    chart: SimpleNamespace,
    day: date,
    posted: date | None,
    stops: bool,
) -> None:
    lines = (
        Line(chart.cash.id, debit=Decimal(10)),
        Line(chart.capital.id, credit=Decimal(10)),
    )
    document: dict[str, Any] = {
        "tenant_id": TENANT,
        "owner": "test",
        "kind": "sale",
        "document_id": uuid.uuid4(),
    }
    ledger.AccountingLedger().book(
        db,
        **document,
        entry=Entry(day, "NGN", lines),
        actor_id=_BY.actor_id,
        posting_day=posted,
    )
    if not stops:
        _opened(db, chart.cash.id, "bank", BOOKED)
        return
    # taken back or not, the figures of those days hold it
    ledger.AccountingLedger().reverse(
        db,
        **document,
        day=date(2026, 8, 9),
        reason="made up",
        actor_id=_BY.actor_id,
    )
    record = _new(db, "bank", [(chart.cash.id, 100, 0)])
    before = day - timedelta(days=1)
    with pytest.raises(ConflictError, match=f"first: {before.day} {before:%B %Y}"):
        closing._book_opening(_BY, record, Act(record.id), BOOKED)


def test_a_journal_by_hand_begins_with_the_books(
    db: Any, chart: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2535. Where it is typed, and again where a draft of before is posted."""
    monkeypatch.setattr(
        hand_journals,
        "_functional_currency",
        stand_in(ledger._functional_currency, lambda *_: "NGN"),
    )
    numbers = iter(range(1, 9))
    monkeypatch.setattr(
        hand_journals,
        "give_one",
        stand_in(give_one, lambda *_: f"JV-{next(numbers)}"),
    )
    context: Any = SimpleNamespace(
        db=db, tenant_id=TENANT, now=BOOKED, actor_id=str(uuid.uuid4())
    )
    ctx: ListContext = context

    def typed(day: date) -> JournalEntry:
        made = hand_journals.create_hand_journal(
            ctx, uuid.uuid4(), {"description": "made up", "posting_date": day}
        )
        for account, side in ((chart.cash, "debit"), (chart.capital, "credit")):
            line = {"journal_id": made, "account_id": account.id, side: Decimal(10)}
            hand_journals.create_hand_line(ctx, uuid.uuid4(), line)
        journal: JournalEntry = db.get(JournalEntry, made)
        return journal

    by: Any = SimpleNamespace(actor_id=_BY.actor_id, tenant_id=TENANT)
    # no set yet: every open day goes; the first set sees no draft
    draft = typed(OPENED)
    first = _opened(db, chart.cash.id, "bank", BOOKED)
    said = "The books begin on 2 August 2026: .* Give a later day; if the balances"
    # its day can't be changed: no later day is asked for the draft itself
    waited = r"begin on 2 August 2026: .* balances\. Void it \(send it back first"
    with pytest.raises(ConflictError, match=waited):
        commands._post(by, draft, Act(draft.id), BOOKED)
    assert draft.posted_at is None
    with pytest.raises(ConflictError, match=said):
        typed(OPENED)
    typed(OPENED + timedelta(days=1))
    # the set taken back: its replacement is of that day too
    closing._reverse_opening(_BY, first, Act(first.id, "made up", OPENED), BOOKED)
    with pytest.raises(ConflictError, match=said):
        typed(OPENED)


BEGIN = (
    "The books begin on 2 August 2026: what is dated before that is in the opening "
    "balances. "
)


def test_a_file_and_a_repeat_begin_with_the_books(
    db: Any, chart: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2535, by the balances in the database; only the currency is said here, and
    that the accounts of the repeated journal take entries."""
    for where in (hand_journals, repeats):
        monkeypatch.setattr(
            where,
            "_functional_currency",
            stand_in(ledger._functional_currency, lambda *_: "NGN"),
        )
    monkeypatch.setattr(
        repeats, "_takes_entries", stand_in(repeats._takes_entries, lambda *_: None)
    )
    monkeypatch.setattr(
        hand_journals, "give_one", stand_in(give_one, lambda *_: "JV-1")
    )
    context: Any = SimpleNamespace(
        db=db, tenant_id=TENANT, now=BOOKED, actor_id=str(uuid.uuid4())
    )
    ctx: ListContext = context
    after = OPENED + timedelta(days=1)

    def filed(day: date) -> object:
        return hand_journals.whole_journal(
            ctx,
            {"posting_date": day.isoformat(), "currency_code": "NGN"},
            [
                ("journal_line", {"account_id": chart.cash.id, "debit": "10"}),
                ("journal_line", {"account_id": chart.capital.id, "credit": "10"}),
            ],
        )

    source = hand_journals.create_hand_journal(
        ctx, uuid.uuid4(), {"description": "made up", "posting_date": OPENED}
    )
    held = JournalRepeat(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        journal_id=source,
        title="made up",
        every="month",
        first_on=OPENED,
        next_on=OPENED,
        made=0,
        stopped=False,
        created_at=BOOKED,
    )
    db.add(held)
    db.flush()
    # no set yet: both go
    assert filed(OPENED) is None
    assert repeats.why_waits(db, held, OPENED) == ""

    _opened(db, chart.cash.id, "bank", BOOKED)
    refused = filed(OPENED)
    assert isinstance(refused, FileRefusal)
    assert (refused.code, refused.field) == ("before_books", "posting_date")
    assert refused.message == (
        f"{BEGIN}Give a later day; if the balances lack it, correct them."
    )
    assert len(refused.message) <= 200, "the check cuts a longer one off"
    assert repeats.why_waits(db, held, OPENED) == (
        f"{BEGIN}Stop this and start it again, leaving this day out."
    )
    # the first day of the books
    assert filed(after) is None
    assert repeats.why_waits(db, held, after) == ""


# ── what the opening balances hold ───────────────────────────────────────────

EARLIER, LATER = BOOKED - timedelta(minutes=1), BOOKED + timedelta(minutes=1)
BEGAN = ledger.Began(date(2026, 1, 10), BOOKED)


def _order(day: date, entered: datetime | None, **more: Any) -> KeptOrder:
    said: dict[str, Any] = {
        "day": day.isoformat(),
        "currency": "NGN",
        "rate": None,
        "lines": [],
    }
    return KeptOrder(
        "expenses",
        uuid.uuid4(),
        "claim",
        uuid.uuid4(),
        said,
        entered_at=entered,
        **more,
    )


@pytest.mark.parametrize(
    ("day", "entered", "held"),
    [
        (9, EARLIER, True),
        (10, EARLIER, True),
        (11, EARLIER, False),
        (9, LATER, False),
        (10, BOOKED, False),
        (11, None, False),
        # as SQLite gives it back
        (10, EARLIER.replace(tzinfo=None), True),
    ],
)
def test_its_day_and_when_it_was_entered_both_count(
    day: int, entered: datetime | None, held: bool
) -> None:
    order = _order(date(2026, 1, day), entered)
    assert ledger.opening_holds(BEGAN, order) is held
    assert not ledger.opening_holds(None, order)
    end = _order(
        date(2026, 1, 2), EARLIER, ended_on=date(2026, 1, day), ended_at=entered
    )
    assert ledger.opening_holds_end(BEGAN, end) is held
    assert not ledger.opening_holds_end(None, end)


def test_the_taking_back_of_an_entry_held_here_is_never_left_out() -> None:
    day = date(2026, 1, 9)
    assert not ledger.opening_holds(BEGAN, _order(day, EARLIER, here=True))
    assert ledger.opening_holds(BEGAN, _order(day, EARLIER, here=True, opening=True))


def test_what_does_not_say_when_it_was_entered_is_refused() -> None:
    with pytest.raises(ConflictError, match="when it was entered"):
        ledger.opening_holds(BEGAN, _order(date(2026, 1, 9), None))
    gone = _order(date(2026, 1, 2), EARLIER, ended_on=date(2026, 1, 9))
    with pytest.raises(ConflictError, match="The taking back of expenses claim"):
        ledger.opening_holds_end(BEGAN, gone)


# ── the press ────────────────────────────────────────────────────────────────


@pytest.fixture
def press(
    db: Any, chart: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """One claim of 5 August taken back on the 6th before it was ever booked. The
    calls are kept instead of carried out: what they ask is what is looked at."""
    said = {
        "day": "2026-08-05",
        "currency": "NGN",
        "rate": "1",
        "lines": [
            [str(chart.cash.id), "10", "0", [], []],
            [str(chart.capital.id), "0", "10", [], []],
        ],
    }
    order = KeptOrder(
        "expenses",
        uuid.uuid4(),
        "claim",
        uuid.uuid4(),
        said,
        ended_on=date(2026, 8, 6),
        entered_at=EARLIER,
        ended_at=EARLIER,
    )
    rounds: list[list[Any]] = []
    # the history takes only what accounting's own manifest declares; the unit
    # set-up installs its own registry again before the next case
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    # no module's own list: only this company's table is here
    monkeypatch.setattr(booking, "_OWN_LISTS", {})
    monkeypatch.setattr(kept, "has_books", lambda: True)
    books = ledger.AccountingLedger()
    monkeypatch.setattr(kept, "bound_ledger", lambda: books)
    monkeypatch.setattr(kept, "own_ledger", lambda: books)
    monkeypatch.setattr(
        kept,
        "ended_before_sent",
        stand_in(booking.ended_before_sent, lambda *a: [order]),
    )
    monkeypatch.setattr(
        kept,
        "run_together",
        stand_in(run_together, lambda ctx, calls: rounds.append(list(calls))),
    )
    standing = uuid.uuid4()
    monkeypatch.setattr(
        commands,
        "standing_entry",
        stand_in(commands.standing_entry, lambda *a: standing),
    )
    ctx: Any = SimpleNamespace(db=db, tenant_id=TENANT, actor_id=str(uuid.uuid4()))
    return SimpleNamespace(ctx=ctx, rounds=rounds, order=order, standing=standing)


def _in_history(press: SimpleNamespace) -> dict[str, object]:
    """What the press left in the history, by the one line it writes."""
    event: AuditEvent = press.ctx.db.scalars(
        select(AuditEvent).where(AuditEvent.action == "booking.kept_booked")
    ).one()
    assert (event.tenant_id, event.actor_type, event.actor_id) == (
        TENANT,
        "user",
        press.ctx.actor_id,
    )
    assert (event.entity_type, event.entity_id) == ("booking_order", str(TENANT))
    return event.details


def test_both_entries_are_booked_and_the_first_locks_for_the_second(
    press: SimpleNamespace,
) -> None:
    done = kept.book_kept(press.ctx)
    assert (done["booked"], done["reversed"]) == (1, 1)
    ((booked,), (reversal,)) = press.rounds
    assert booked[0] is commands.KEPT
    assert reversal[0] is commands.KEPT_REVERSE
    assert (booked[1].entry.day, booked[1].back_on) == (
        date(2026, 8, 5),
        date(2026, 8, 6),
    )
    assert (reversal[1].record_id, reversal[1].day) == (
        press.standing,
        date(2026, 8, 6),
    )
    assert _in_history(press) == {
        "opening_day": None,
        "booked": 1,
        "opening": 0,
        "reversed": 1,
        "waits_for": [],
        "left_to_opening": [],
    }


@pytest.mark.parametrize("later", [None, date(2026, 9, 1)])
def test_a_closed_month_takes_neither_or_both(
    press: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, later: date | None
) -> None:
    """The first open month takes both; without one the document waits whole."""
    monkeypatch.setattr(
        ledger.AccountingLedger,
        "books_on",
        lambda self, db, tenant_id, entry: later,
    )
    asked: list[date] = []

    def open_day(db: Any, tenant_id: uuid.UUID, day: date) -> date | None:
        asked.append(day)
        return None if later is None else day

    monkeypatch.setattr(commands, "open_day", stand_in(commands.open_day, open_day))
    done = kept.book_kept(press.ctx)
    history = _in_history(press)
    if later is None:
        assert (done["booked"], done["waiting"], press.rounds) == (0, 1, [])
        waits = f"expenses {press.order.document_id} of 2026-08-06"
        assert (history["booked"], history["waits_for"]) == (0, [waits])
        return
    assert (history["booked"], history["waits_for"]) == (1, [])
    ((booked,), (reversal,)) = press.rounds
    assert booked[1].posting_day == later
    # never before the entry it takes back
    assert asked == [later]
    assert booked[1].back_on == later == reversal[1].day


def test_the_button_asks_nothing() -> None:
    button = next(
        action
        for one in module.lists
        for action in one.actions
        if action.code == "book_kept"
    )
    assert button.fields == ()
    # one at a time, taken before the pressed month is locked
    assert button.first is kept.turn
