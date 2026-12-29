"""A daily total after its sender was restored from a backup (D-1806, MF01):
which takes a lost one's place, which waits, which a person decides. Written new,
not run.

Made-up amounts: backup 10 March, confirm 12 March; booked here before the
confirm: #56 for 8 March 100, #57 for 9 March 250. Stand-ins: no database."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_durable_timers
import pytest
from dotmac_accounting import (
    after_press,
    book_again,
    control_figures,
    day_vat,
    total_vat,
    totals_flow,
    totals_restore,
)
from dotmac_accounting.commands import (
    AGAIN,
    AGAIN_BY_ITSELF,
    KEPT,
    RESTORED,
    TAKEN_OUT,
    TOTAL,
    RestoredBooking,
    TakenOut,
)
from dotmac_accounting.manifest import module as accounting
from dotmac_accounting.models import (
    AccountingDimensionValue,
    OpeningUse,
    UnsettledPayment,
)
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in

_CONFIRMED = datetime(2026, 3, 12, tzinfo=UTC)
_BEFORE = datetime(2026, 3, 10, tzinfo=UTC)
_AFTER = datetime(2026, 3, 13, tzinfo=UTC)
_EIGHTH, _NINTH = date(2026, 3, 8), date(2026, 3, 9)
#: What the history was given; the real writer refuses a name nobody declared.
_HISTORY: list = []
_DB = SimpleNamespace(
    flush=lambda: None, get=lambda *a: None, info={}, add=_HISTORY.append
)


@pytest.fixture(autouse=True)
def turns(monkeypatch) -> list:
    """The company's turn is a database lock: here only that it was taken."""
    taken: list = []

    def take(db, tenant_id, **how) -> bool:
        taken.append(tenant_id)
        return True

    monkeypatch.setattr(control_figures, "restored_turn", take)
    monkeypatch.setattr(totals_restore.ledger, "restored_turn", take)
    return taken


def _lines(amount):
    """A sale of ``amount`` as a total says it."""
    return [
        ["role:receivable", amount, "0", [], []],
        ["role:revenue", "0", amount, [], []],
    ]


def _row(number, day, amount, told, *, mark="", came=_BEFORE, **more):
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "currency": "NGN",
            "number": number,
            "day": day,
            "module": "billing",
            "rate": "",
            "amount": Decimal(amount),
            "amounts_fingerprint": f"{day}:{amount}",
            "mark": mark,
            "received_at": came,
            "told_id": told,
            "total_id": told,
            "booked_number": None,
            "entry_n": None,
            "replaced_by": None,
            "settled_how": "",
            "counts": None,
            "counts_by": "",
            "counts_at": None,
            "counts_why": "",
            "tax_words": {},
            "application": "sub",
            "sender": "s",
            "held": "",
            "listed": None,
            "vat_placed": False,
            "vat_note": "",
            "same_amounts_seen_on": None,
            "figures": None,
            "message": {
                "day": day.isoformat(),
                "lines": _lines(amount),
                "members": [["billing", "posting", f"{day}:{amount}", "book"]],
            },
        }
        | more
    )


def _new(number, day, amount, told, **more):
    return _row(number, day, amount, told, mark="after", came=_AFTER, **more)


def _said_members(row) -> list:
    return (row.message or {}).get("members", [])


@pytest.fixture
def book(monkeypatch):
    """The receipts and whether the sender's lists are read. What came before the
    confirm is in the books, but for ``unbooked``; ``open()``: the open lines, by
    the sender's id of the total."""
    state = SimpleNamespace(rows=[], read=False, unbooked=[], connected=True)
    # compared and ready was pressed, and nothing has waited too long
    state.recovering, state.late, state.lines = False, False, {}
    state.elsewhere = []  # receipts of other days, which no question here loads
    state.came = set()  # the totals a press has put in
    state.on_another = {}  # VAT an entry holds on an account that isn't VAT's
    state.unread = {}  # why one can't be read, by the sender's id of the total
    _HISTORY.clear()
    install_audit_actions(AuditActionRegistry.from_manifests([accounting]))

    def stands(row) -> bool:
        return row.entry_n != 0 and (
            row.total_id in state.came
            or any(
                old.total_id == row.total_id
                and old.received_at is not None
                and old.received_at < _CONFIRMED
                and not any(old is one for one in state.unbooked)
                for old in state.rows + state.elsewhere
            )
        )

    def own(db, tenant_id, row):
        if not stands(row) or not totals_restore._bookable(row):
            return None
        return SimpleNamespace(id=row.total_id, number=f"J-{row.total_id}")

    def ever(db, tenant_id, row) -> bool:
        return any(
            old.total_id == row.total_id
            and old.received_at < _CONFIRMED
            and not any(old is one for one in state.unbooked)
            for old in state.rows
        )

    def listed(db, tenant_id, row, reason) -> None:
        row.listed = str(uuid4())
        bookable = totals_restore._bookable(row)
        vat_only = not bookable and not totals_restore.unread(row)
        state.lines[row.listed] = SimpleNamespace(
            id=row.listed,
            reason=reason,
            settled_at=None,
            entry={} if bookable else None,
            amount=total_vat.vat_of(row) if vat_only else row.amount,
        )

    def line_of(view, row):
        line = state.lines.get(row.listed)
        return line if line is not None and line.settled_at is None else None

    def withdraw(db, tenant_id, row) -> None:
        if row.listed in state.lines:
            state.lines[row.listed].settled_at = _AFTER

    def still_open() -> dict[str, str]:
        return {
            row.told_id: state.lines[row.listed].reason
            for row in state.rows
            if row.listed in state.lines and state.lines[row.listed].settled_at is None
        }

    def identity(db, tenant_id, row) -> tuple[str, str, str]:
        if why := state.unread.get(row.total_id):
            raise ValueError(why)  # as the real one, which reads it
        return "billing", "total", row.total_id

    state.open = still_open
    for name, instead in {
        "_rows": lambda *a, **k: state.rows,
        "_read_to_end": lambda *a: state.read,
        "_connected": lambda *a: state.connected,
        "_list": listed,
        "_refusal_line": line_of,
        "withdraw": withdraw,
        "own_entry": own,
        "vat_in_ledger": stand_in(
            totals_restore.vat_in_ledger,
            lambda db, tenant_id, row: (
                day_vat.vat_said([row]) - state.on_another.get(row.total_id, 0)
                if own(db, tenant_id, row) is not None
                else Decimal(0)
            ),
        ),
        "ever_booked": ever,
        "_books_nothing": lambda *a: False,
        "ever_in_register": lambda *a: False,
        "_vat_standing": lambda db, tenant_id, row: (
            row.figures if row.figures and row.vat_placed and stands(row) else []
        ),
        "_identity": identity,
        # the short messages here say no owner; the PostgreSQL cases read whole ones
        "unread": stand_in(
            totals_restore.unread, lambda row: state.unread.get(row.total_id, "")
        ),
        "_naming": lambda db, tenant_id, currency, numbers: [
            row
            for row in state.rows + state.elsewhere
            if row.currency == currency
            and numbers & set((row.message or {}).get("takes_back", ()))
        ],
        "recovering": lambda *a: state.recovering,
        "_wait_days": lambda *a: 2,
        "_waited": lambda *a: state.late,
        "company_day": lambda *a: date(2026, 3, 13),
        "_applications": lambda *a: ["sub"],
        "present_mark": lambda *a: ("after", _CONFIRMED),
    }.items():
        monkeypatch.setattr(totals_restore, name, instead)

    def kept(*, keep) -> list:
        """What a question to the database about every receipt hands over."""
        return [row for row in state.rows + state.elsewhere if keep(row)]

    for name, instead in {
        "tax_register": lambda: state,  # there is one; what stands is asked above
        "_holding": lambda db, tenant_id, documents: kept(
            keep=lambda row: documents & {(m[0], m[2]) for m in _said_members(row)}
        ),
        "_of_day": lambda books, db, tenant_id, application, day, currency: kept(
            keep=lambda row: (row.day, row.currency) == (day, currency)
        ),
        "_of_period": lambda db, tenant_id, first, last: kept(
            keep=lambda row: first <= row.day <= last
        ),
        "_taking_back": lambda db, tenant_id, last: kept(
            keep=lambda row: (
                row.day <= last
                and row.counts is not False
                and any(m[3] == "end" for m in _said_members(row))
            )
        ),
        "_named": lambda books, db, tenant_id, back: kept(
            keep=lambda row: (
                row.application == back.application
                and row.number in back.message.get("takes_back", ())
            )
        ),
    }.items():
        monkeypatch.setattr(after_press, name, instead)
    # what Billing's catalogue says; the comparison itself is the real one
    monkeypatch.setattr(day_vat, "_tax_roles", lambda owner: {"output_tax_settled"})
    return state


def _arrives(book, new) -> None:
    book.rows.append(new)
    totals_restore.arrived(_DB, uuid4(), new, "sub", "after", _CONFIRMED)


def _lost_57(book):
    survivor = _row(56, _EIGHTH, "100", "a", mark="after")  # told again
    lost = _row(57, _NINTH, "250", "b")
    book.rows = [survivor, lost]
    return lost


def _view(book) -> totals_restore.View:
    view = totals_restore.view_of(_DB, uuid4(), "sub")
    assert view is not None
    return view


def _doc(*ids, amount="0") -> dict:
    members = [["billing", "posting", one, "book"] for one in ids]
    return {"lines": _lines(amount), "members": members}


# -- which takes a place, which waits -----------------------------------------


def test_the_lost_day_made_again_under_its_number_books_nothing(book) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "250", "c")
    _arrives(book, new)
    assert (new.total_id, new.booked_number, new.held) == ("b", 57, "")
    assert new.vat_placed and lost.replaced_by == new.id and not book.open()


def test_a_late_document_shifts_the_numbers(book) -> None:
    lost = _lost_57(book)
    late = _new(57, _EIGHTH, "10", "c")
    _arrives(book, late)
    assert late.held == "" and late.booked_number is None  # booked: nothing lost
    again = _new(58, _NINTH, "250", "d")
    _arrives(book, again)
    assert (again.total_id, again.booked_number) == ("b", 57)
    assert lost.replaced_by == again.id and not book.open()


def test_other_amounts_list_both_and_book_neither(book) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    assert new.held and lost.replaced_by is None
    lines = book.open()
    assert set(lines) == {"b", "c"}
    assert "'Take out' takes its entry" in lines["b"]
    assert "'Book again' books it" in lines["c"]
    for reason in lines.values():  # each line names the whole group
        assert "number 57 of 2026-03-09 (250" in reason and "(260" in reason
        assert "in the books as J-b" in reason
        assert "NGN receivable 10; NGN revenue -10; NGN VAT 0" in reason


def test_before_it_is_certain_it_is_kept_and_not_booked(book) -> None:
    lost = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)
    assert new.held and not book.open() and lost.replaced_by is None
    book.read = True
    assert totals_restore.judge(_DB, uuid4()) == []
    assert set(book.open()) == {"b", "c"}


def test_of_two_equal_totals_of_a_day_only_the_lost_one_is_replaced(book) -> None:
    survivor = _row(56, _NINTH, "250", "a", mark="after", message=_doc("A"))
    lost = _row(57, _NINTH, "250", "b", message=_doc("B"))
    book.rows = [survivor, lost]
    first = _new(57, _NINTH, "250", "c", message=_doc("B"))
    second = _new(58, _NINTH, "250", "d", message=_doc("C"))
    _arrives(book, first)
    _arrives(book, second)
    assert first.booked_number == 57 and survivor.replaced_by is None
    assert second.booked_number is None and second.held == ""  # booked


def test_the_same_total_by_another_road_keeps_the_first_identity(book) -> None:
    _lost_57(book)
    first = _new(57, _NINTH, "250", "c")
    _arrives(book, first)
    other = _new(57, _NINTH, "250", "c")
    _arrives(book, other)
    assert (other.total_id, other.booked_number) == ("b", 57) and other.vat_placed


def test_vat_only_with_other_amounts_is_held_and_listed(book) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c", message={"lines": []})
    _arrives(book, new)
    assert new.held and lost.replaced_by is None
    assert set(book.open()) == {"b", "c"}
    assert "It carries VAT only" in book.open()["c"]


def test_one_kept_before_a_second_restore_and_never_booked_just_goes(book) -> None:
    """Nobody pressed: it never stood, so gone at the sender it counts nowhere,
    has no line and is booked by nothing later."""
    kept = _row(58, _NINTH, "260", "c", held=totals_restore._WAITS_TO_BE_JUDGED)
    book.rows, book.unbooked = [kept], [kept]
    assert totals_restore.judge(_DB, uuid4()) == []
    assert kept.held and not book.open()  # the lists are not read yet
    book.read = True
    assert totals_restore.judge(_DB, uuid4()) == []
    assert (kept.held, kept.entry_n) == ("", 0) and not book.open()
    assert totals_restore.held_back(_DB, uuid4())


def test_a_total_that_never_comes_back_is_listed_and_one_replaced_is_not(book) -> None:
    _lost_57(book)
    book.read = True
    totals_restore.judge(_DB, uuid4())
    ((told, reason),) = book.open().items()
    assert told == "b"
    assert "typed again under another day: look there first" in reason


# -- a differing total is booked by no road -----------------------------------


def _register(calls: list, placed: dict | None = None) -> SimpleNamespace:
    """The tax register over ``calls``. ``placed``: figures that stood before."""
    placed = placed or {}

    def standing(db, tenant_id, total):
        mine = [
            call for call in calls if f"{call['source_ref']}:".startswith(f"{total}:")
        ]
        taken = sum(":left-out" in call["source_ref"] for call in mine)
        put = len(mine) - taken + (total in placed)
        figures = []
        if put > taken:
            figures = placed.get(total) or mine[0]["figures"]
        return figures, put, taken

    return SimpleNamespace(
        record=lambda db, tenant_id, **said: calls.append(said) or (True, ""),
        standing=standing,
    )


@pytest.fixture
def road(book, monkeypatch):
    """The flow's own ``apply`` over the stand-in receipts. ``queued``: what
    would be booked; ``registered``: what reached the VAT register."""
    book.rows = [
        _row(56, _EIGHTH, "100", "a", mark="after"),
        _row(57, _NINTH, "250", "b"),
    ]
    book.queued, book.registered, book.last = [], [], None

    def add(row) -> None:
        row.id = uuid4()
        book.rows.append(row)
        book.last = row

    db = SimpleNamespace(
        scalar=lambda q: book.last, add=add, flush=lambda: None, get=_DB.get
    )
    register = _register(book.registered)
    monkeypatch.setattr(total_vat, "partner", lambda point: register)
    monkeypatch.setattr(total_vat, "words", lambda *a: {})
    monkeypatch.setattr(totals_flow, "_keep_words", lambda *a: None)
    monkeypatch.setattr(control_figures, "confirmed_since", lambda *a: _CONFIRMED)
    monkeypatch.setattr(
        dotmac_durable_timers,
        "enqueue_task",
        lambda db, **kw: book.queued.append(kw),
    )

    def told(connection, *, mark="after", row_id="c") -> None:
        figure = ["NGN", "2026-03-09", "VAT", "standard", "0.075", "output", False]
        record = {
            "number": 57,
            "owner": "billing",
            "day": "2026-03-09",
            "currency": "NGN",
            "lines": [
                ["role:receivable", "260", "0", [], []],
                ["role:revenue", "0", "260", [], []],
            ],
            "members": [["billing", "posting", "made-again", "book"]],
            "tax": [[*figure, "242", "18", "0"]],
        }
        totals_flow.queue_total(
            db,
            SimpleNamespace(
                tenant_id=uuid4(),
                installation_id=connection,
                payload={
                    "id": row_id,
                    "record": record,
                    "source_application": "sub",
                    "restore": mark,
                },
            ),
        )

    book.told, book.db = told, db
    return book


def _nothing_booked(road) -> None:
    assert road.queued == [] and road.registered == []


def test_a_differing_total_is_not_booked_when_it_arrives(road) -> None:
    road.told("first")
    assert road.last.figures  # it has VAT the register would take
    assert road.last.held and not road.last.vat_placed
    assert set(road.open()) == {"b", "c"}
    _nothing_booked(road)


def test_nor_when_it_is_delivered_again(road) -> None:
    road.told("first")
    road.told("first")
    assert set(road.open()) == {"b", "c"}
    _nothing_booked(road)


def test_nor_by_another_connection(road) -> None:
    road.told("first")
    held = road.last
    road.last = None  # another sender's numbers: nothing found under this one
    road.told("second")
    assert road.last is not held and road.last.booked_number == 57
    _nothing_booked(road)


def test_nor_by_the_jobs_that_judge_and_place_vat(road) -> None:
    road.told("first")
    road.last.received_at = _AFTER
    road.read = True
    assert totals_restore.judge(road.db, uuid4()) == []
    total_vat.place(road.db, uuid4(), road.last, _AFTER)
    _nothing_booked(road)


def test_nor_by_the_month_button_or_the_job_that_books_again() -> None:
    listed, other = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    db = SimpleNamespace(scalars=lambda q: [str(listed.id)])
    assert book_again._one_by_one(db, uuid4(), [listed, other]) == [other]


@pytest.mark.parametrize(
    "said", [{"counts": False, "counts_why": "typed twice"}, {"entry_n": 0}]
)
def test_nor_told_again_after_a_no_or_a_take_out(road, monkeypatch, said) -> None:
    monkeypatch.setattr(control_figures, "BACK", [])
    road.told("first")
    road.last.held = ""
    for name, value in said.items():
        setattr(road.last, name, value)
    road.told("first")
    _nothing_booked(road)


# -- MONEY's cures -----------------------------------------------------------


def test_an_equal_total_is_not_booked_again_after_another_was_doubted(book) -> None:
    lost = _lost_57(book)
    late = _new(57, _NINTH, "10", "c")
    _arrives(book, late)
    assert lost.replaced_by is None and "c" in book.open()
    again = _new(58, _NINTH, "250", "d")
    _arrives(book, again)
    assert (again.total_id, again.booked_number, again.held) == ("b", 57, "")
    assert lost.replaced_by == again.id and late.listed is None and late.held
    assert totals_restore.judge(_DB, uuid4()) == [late]  # judged anew: ordinary


def test_a_lost_total_received_twice_is_one_lost_total(book) -> None:
    first = _lost_57(book)
    book.rows.append(_row(57, _NINTH, "250", "b"))
    book.read = True
    totals_restore.judge(_DB, uuid4())
    assert first.listed and len(book.lines) == 1


def test_and_takes_one_newcomer_only(book) -> None:
    _lost_57(book)
    book.rows.append(_row(57, _NINTH, "250", "b"))
    _arrives(book, _new(57, _NINTH, "250", "c"))
    second = _new(58, _NINTH, "250", "d", message=_doc("another"))
    _arrives(book, second)
    assert second.booked_number is None and second.total_id == "d"


def test_one_documents_own_total_made_again_takes_its_place_at_once(book) -> None:
    said = {"lines": ["a line"], "document": ["invoice", "x"]}
    lost = _lost_57(book)
    lost.amounts_fingerprint = None
    lost.message = {**said, "number": 57, "checksum": "one"}
    new = _new(
        58,
        _NINTH,
        "250",
        "c",
        amounts_fingerprint=None,
        message={**said, "number": 58, "checksum": "two"},
    )
    _arrives(book, new)  # the lists are not read, no number used again
    assert (new.booked_number, new.held) == (57, "")
    assert lost.replaced_by == new.id


def test_the_receipts_are_read_again_after_the_lock(book, monkeypatch) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "250", "c")
    reads = iter([[new], [*book.rows, new]])
    monkeypatch.setattr(totals_restore, "_rows", lambda *a, **k: next(reads))
    totals_restore.arrived(_DB, uuid4(), new, "sub", "after", _CONFIRMED)
    assert new.booked_number == 57 and lost.replaced_by == new.id


def test_no_return_until_a_restored_senders_totals_are_read(monkeypatch) -> None:
    """With Integration (the companion fills ``UNREAD``) and without it (no
    receipt names an application) the answer is the same as at f9bcb8e7dc."""
    connection, read = uuid4(), set()
    monkeypatch.setattr(total_vat, "_days_differ", lambda *a: "")
    monkeypatch.setattr(totals_restore, "present_mark", lambda *a: ("x", _CONFIRMED))
    monkeypatch.setattr(totals_restore, "connections_of", lambda *a: {connection})
    monkeypatch.setattr(
        totals_restore, "connections_of_application", lambda *a: {connection}
    )
    monkeypatch.setattr(totals_restore, "read_connections", lambda *a, **k: read)

    class Found(list):
        def all(self) -> list:
            return self

    # the applications are asked for each once; nothing else is found
    figures: list = []
    db = SimpleNamespace(
        scalar=lambda q: 0,
        scalars=lambda q: Found(["sub"] if "DISTINCT" in str(q) else []),
        execute=lambda q: Found(figures if "control_figures" in str(q) else []),
    )
    assert totals_restore.not_read_since_restore in total_vat.UNREAD
    said = total_vat._filing_stops(db, uuid4(), _EIGHTH, _NINTH)
    assert "not all been read" in said
    read.add(connection)
    # D-2423: no figure, and one of before the restore, don't say it is complete
    for mark, came, silent in (("", _BEFORE, False), ("x", _AFTER, True)):
        said = totals_restore.not_read_since_restore(db, uuid4(), _EIGHTH, _NINTH)
        assert "has not said since, by a control figure" in said
        figures.append(
            SimpleNamespace(sender=str(connection), mark=mark, received_at=came)
        )
        said = totals_restore.not_read_since_restore(db, uuid4(), _EIGHTH, _NINTH)
        assert (said == "") is silent
    # A6: switched off or retired, nothing reads it: that is not "read"
    with monkeypatch.context() as off:
        off.setattr(totals_restore, "connections_of", lambda *a: set())
        said = total_vat._filing_stops(db, uuid4(), _EIGHTH, _NINTH)
        assert "no connection reads its daily totals any more" in said
    read.clear()
    monkeypatch.setattr(total_vat, "UNREAD", [])
    monkeypatch.setattr(total_vat, "_not_all_here", lambda *a: "")
    assert total_vat._filing_stops(db, uuid4(), _EIGHTH, _NINTH) == ""


def test_the_close_names_what_asks_a_person_and_nothing_else(book) -> None:
    """D-2317, D-2361: 250 became 260. The month names both, by their own receipts
    though both are number 57, and the one the sender still has goes the ordinary
    way. The day before has neither."""
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    said = totals_restore.at_the_close(_DB, uuid4(), _NINTH)
    assert set(said) == {lost.id, new.id}
    assert (
        "total billing NGN #57 of 2026-03-09 (250.00) is in the books"
        in (said[lost.id])
    )
    assert "'Take out'" in said[lost.id]
    assert "(260.00) counts and is not in the books" in said[new.id]
    assert "'Book again'" in said[new.id]
    assert totals_restore.at_the_close(_DB, uuid4(), _EIGHTH) == {}


def test_the_close_says_what_is_not_known_yet(book) -> None:
    lost = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)
    said = totals_restore.at_the_close(_DB, uuid4(), _NINTH)
    assert "whether the sender still has it is not known" in said[lost.id]
    assert "'Does it count?'" not in said[lost.id]  # it has no line to press yet
    assert said[new.id].endswith("(260.00) waits until the sender's lists are read")


def test_the_close_leaves_out_what_is_gone_and_was_never_booked(book) -> None:
    """Also once the connection is retired and the lists can't be read any more: one
    that went out stays out until the sender tells it again."""
    lost = _lost_57(book)
    book.unbooked, book.read = [lost], True
    assert totals_restore.at_the_close(_DB, uuid4(), _NINTH) == {lost.id: ""}
    lost.entry_n, book.read = 0, False
    assert _view(book).counts(lost) is None
    assert totals_restore.at_the_close(_DB, uuid4(), _NINTH) == {lost.id: ""}
    lost.mark, lost.held = "after", totals_restore._LISTED  # told again
    said = totals_restore.at_the_close(_DB, uuid4(), _NINTH)
    assert "counts and is not in the books" in said[lost.id]


def test_only_a_reversal_of_what_nothing_sells_stops_the_return(
    book, monkeypatch
) -> None:
    """N3a, P1: a reversal that is not in the ledger, here one no job has looked at
    yet, leaves the register right where its sales are here and count, refused in the
    ledger or not. It stops the return, and is named, where a sale it takes back is in
    no total that counts (Codex 2)."""
    for name in ("_days_differ", "_not_all_here"):
        monkeypatch.setattr(total_vat, name, lambda *a: "")
    monkeypatch.setattr(total_vat, "UNREAD", [])
    sale = _row(2, _EIGHTH, "322.50", "sale", message=_doc("A", "B", amount="322.50"))
    back = _reversal(3, "back", "A", "B", amount="322.50")
    book.rows, book.unbooked = [sale, back], [sale]

    class Found(list):
        def all(self) -> list:
            return self

    def scalars(query) -> Found:
        assert "refused_bookings" not in str(query)  # it has no line yet
        return Found()

    db = SimpleNamespace(scalars=scalars, execute=lambda query: Found())

    def stops() -> str:
        return total_vat._filing_stops(db, uuid4(), _EIGHTH, _NINTH)

    assert stops() == ""
    sale.message = _doc("A", amount="107.50")  # it only ever held A
    said = stops()
    assert "NGN daily total number 3 of 2026-03-09 takes a sale back" in said
    assert said.endswith("the sender has to say that sale")
    book.came.add("back")  # in the ledger: what stands was asked when it was booked
    assert stops() == ""
    book.came.clear()
    sale.message, sale.counts = _doc("A", "B", amount="322.50"), False
    assert "number 3 of 2026-03-09" in stops()


def _figure(tax: str) -> list:
    """One VAT figure as a total says it: ..., taken back, base, tax."""
    where = ["NGN", "2026-03-09", "VAT", "standard", "0.075", "output"]
    return [*where, False, "242", tax, "0"]


def test_the_lines_say_both_vat_amounts(book) -> None:
    lost = _lost_57(book)
    lost.figures, lost.vat_placed = [_figure("17")], True
    _arrives(book, _new(57, _NINTH, "260", "c", figures=[_figure("18")]))
    reason = book.open()["c"]
    assert "(250, VAT 17" in reason and "(260, VAT 18" in reason
    assert "NGN receivable 10; NGN revenue -10; NGN VAT 1" in reason


def test_equal_documents_with_other_vat_take_no_place(book) -> None:
    """Change 5: a total carries the VAT of its whole day."""
    lost = _lost_57(book)
    lost.figures, lost.vat_placed = [_figure("17")], True
    new = _new(57, _NINTH, "250", "c", figures=[_figure("22")])
    _arrives(book, new)
    assert new.held and new.booked_number is None
    assert set(book.open()) == {"b", "c"}


def test_an_old_one_that_was_refused_is_not_taken_out(book) -> None:
    lost = _lost_57(book)
    book.unbooked = [lost]
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    assert new.held == "" and not book.open()  # nothing stands beside it


# -- a whole day, a person's word (changes 5 and 6) ---------------------------


def _said(view, row, counts, why="compared by telephone"):
    return totals_restore.say(view, row, counts, why=why, by="user:a", now=_AFTER)


def _day_of_two(book) -> tuple:
    """A 107.50 and B 215 of one day, all the VAT of 22.50 on A; both gone."""
    a = _row(57, _NINTH, "107.50", "a", figures=[_figure("22.50")], vat_placed=True)
    b = _row(58, _NINTH, "215", "b")
    a.message, b.message = _doc("A", amount="107.50"), _doc("B", amount="215")
    book.rows, book.read = [a, b], True
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"a", "b"}
    return a, b


def test_a_word_is_given_for_the_whole_day(book) -> None:
    a, b = _day_of_two(book)
    said = _said(_view(book), b, True)
    assert {one.told_id for one in said} == {"a", "b"}
    assert a.counts is b.counts is True and a.counts_why == "compared by telephone"
    assert not book.open()  # they stand and count now
    view = _view(book)
    assert [view.asks(one) for one in (a, b)] == ["", ""]


def _taxed(ident: str, owed: str, vat: str) -> dict:
    """What a total says whose lines book ``vat``."""
    said = _doc(ident, amount=owed)
    said["lines"].append(["role:output_tax_settled", "0", vat, [], []])
    return said


def _codex_five(book) -> tuple:
    """A 107.50 carries 22.50 for itself and for B 215. B is told again as it was;
    a new A of 129 carries 24."""
    a = _row(57, _NINTH, "107.50", "a", figures=[_figure("22.50")], vat_placed=True)
    b = _row(58, _NINTH, "215", "b", mark="after")
    a.message, b.message = _taxed("A", "107.50", "7.50"), _taxed("B", "215", "15")
    book.rows, book.read = [a, b], True
    new = _new(57, _NINTH, "129", "c", figures=[_figure("24")])
    new.message = _taxed("A", "129", "9")
    _arrives(book, new)
    assert set(book.open()) == {"a", "c"}
    return a, b, new


def test_a_word_never_splits_the_vat_of_a_day(book, monkeypatch) -> None:
    """A2 (Codex 5), J4: without the new A the ledger would hold VAT of 15 for B
    and the register none. "No" to it is kept, for the old A still asks; the press
    is refused, and nothing moved."""
    a, b, new = _codex_five(book)
    _said(_view(book), new, False)
    assert new.counts is False and set(book.open()) == {"a"}
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="book VAT of 15 and bring 0 to"):
        press(a, totals_restore.OUT)
    assert not ran and set(book.open()) == {"a"}
    assert a.entry_n is None and b.entry_n is None


@pytest.mark.parametrize("new_first", [True, False])
def test_a_day_typed_again_is_kept_as_it_was_by_two_words(book, new_first) -> None:
    """D-2321: "no" to the new A and "yes" to the old one, in either order: 107.50
    and 215 stay, with 22.50 in the ledger and in the register."""
    a, b, new = _codex_five(book)
    new.message = _taxed("typed again", "129", "9")
    words = [(new, False), (a, True)]
    for row, counts in words if new_first else reversed(words):
        _said(_view(book), row, counts)
    assert not book.open() and (a.counts, b.counts, new.counts) == (True, None, False)
    view = _view(book)
    assert [view.asks(one) for one in (a, b, new)] == ["", "", ""]
    assert day_vat.vat_said([a, b]) == day_vat._brought([a, b]) == Decimal("22.50")


def _dollars_and_vat(book, *, back: bool) -> tuple:
    """A dollar document of 107.50 with VAT of 7.50, and the total of VAT only that
    carries its figures; both booked and lost. ``back``: a credit note."""
    said = {"currency": "USD", "vat_placed": True}
    own = _row(3, _NINTH, "107.50", "t", rate="1500", **said)
    own.message = _taxed("T", "107.50", "7.50")
    figure = _figure("7.50")
    if back:
        own.message["lines"] = [
            [role, credit, debit, *more]
            for role, debit, credit, *more in own.message["lines"]
        ]
        figure[6] = True
    only = _row(4, _NINTH, "0", "v", figures=[figure], **said)
    only.message = {"lines": [], "members": []}
    return own, only


@pytest.mark.parametrize("own_first", [True, False])
def test_a_dollar_document_and_its_vat_are_kept_by_two_words(book, own_first) -> None:
    """D-2322: each is said by itself; after both USD 7.50 stands in the ledger and
    in the register."""
    own, only = _dollars_and_vat(book, back=False)
    book.rows, book.read = [own, only], True
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"t", "v"}
    first, second = (own, only) if own_first else (only, own)
    _said(_view(book), first, True)
    assert set(book.open()) == {second.told_id}
    _said(_view(book), second, True)
    assert not book.open() and own.counts is only.counts is True
    assert day_vat.vat_said([own]) == day_vat._brought([only]) == Decimal("7.50")


def test_a_lost_credit_note_with_vat_holds_no_naira_sale(book, monkeypatch) -> None:
    """D-2360: the dollar credit note can't go out and stays by two words; then the
    lost sale of 107.50 goes, which is typed again under another day: 107.50 and
    VAT 7.50 are left, not 215 and 15."""
    own, only = _dollars_and_vat(book, back=True)
    sale = _row(57, _NINTH, "107.50", "s", figures=[_figure("7.50")], vat_placed=True)
    sale.message = _taxed("S", "107.50", "7.50")
    again = _row(58, _EIGHTH, "107.50", "again", mark="after")
    again.message = _taxed("S2", "107.50", "7.50")
    again.figures, again.vat_placed = [_figure("7.50")], True
    book.rows, book.read = [own, only, sale, again], True
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"t", "v", "s"}
    _said(_view(book), own, True)
    _said(_view(book), only, True)
    assert set(book.open()) == {"s"}
    ran, press = _pressed(book, monkeypatch, needed=False)
    press(sale, totals_restore.OUT)
    assert [command for command, _, _ in ran] == [TAKEN_OUT]
    assert ran[0][1].record_id == sale.id and sale.entry_n == 0
    assert own.entry_n is only.entry_n is again.entry_n is None


def test_two_totals_that_do_not_count_are_said_one_by_one(book, monkeypatch) -> None:
    """D-2360: A carries the VAT of B; both were taken out and are told again. "No"
    to A, then "no" to B: nothing stands and nothing is open. In between B alone is
    refused."""
    a = _row(57, _NINTH, "107.50", "a", mark="after", figures=[_figure("22.50")])
    b = _row(58, _NINTH, "215", "b", mark="after")
    a.message, b.message = _taxed("A", "107.50", "7.50"), _taxed("B", "215", "15")
    book.rows, book.read = [a, b], True
    for one in (a, b):
        one.entry_n, one.held = 0, totals_restore._LISTED
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"a", "b"}
    _said(_view(book), a, False)
    assert set(book.open()) == {"b"}
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="book VAT of 15 and bring 0 to"):
        press(b, totals_restore.BOOK)
    _said(_view(book), b, False)
    assert not ran and not book.open()


def test_nor_does_a_press(book, monkeypatch) -> None:
    a, b, new = _codex_five(book)
    ran, press = _pressed(book, monkeypatch, needed=False)
    new.counts, new.counts_by, new.counts_why = False, "user:a", "said before"
    with pytest.raises(ConflictError, match="carries the VAT of its whole day"):
        press(a, totals_restore.OUT)
    assert not ran and a.entry_n is None
    new.counts = None
    press(a, totals_restore.OUT)  # 129 and 215 with 24
    assert [command for command, _, _ in ran] == [TAKEN_OUT, RESTORED]


def test_a_day_the_sender_told_apart_before_may_stay_as_it_was(book) -> None:
    """A document whose tax the sender never registered: 5 more in the lines than
    in the figures, before and after. It is no fault of the press."""
    old = _row(57, _NINTH, "107.50", "a", figures=[_figure("2.50")], vat_placed=True)
    old.message = _taxed("A", "107.50", "7.50")
    new = _new(57, _NINTH, "129", "c", figures=[_figure("4")])
    new.message = _taxed("A", "129", "9")
    book.rows, book.read = [old, new], True
    assert day_vat.split(_view(book), [old, new]) == ""
    new.figures = [_figure("3")]
    assert "book VAT of 9 and bring 3" in day_vat.split(_view(book), [old, new])


def test_a_day_told_whole_and_never_booked_is_booked_as_it_comes(book) -> None:
    """The second door of A2: 129 and 215 of one day are new and bring 4 of their
    24, which the sender never registered. Nothing stood here, its list is read and
    nobody said a word: booked as any other day. Without one of the three it is
    refused."""
    one = _new(60, _NINTH, "129", "c", figures=[_figure("4")])
    other = _new(61, _NINTH, "215", "d")
    one.message, other.message = _taxed("C", "129", "9"), _taxed("D", "215", "15")
    book.rows, book.read = [one, other], True
    assert day_vat.split(_view(book), [one, other]) == ""
    book.read = False
    said = day_vat.split(_view(book), [one, other])
    assert "book VAT of 24 and bring 4 to" in said
    book.read, other.counts = True, False
    said = day_vat.split(_view(book), [one, other])
    assert "book VAT of 9 and bring 4 to" in said
    other.counts = None
    old = _row(57, _NINTH, "10.75", "a", message=_taxed("A", "10.75", "0.75"))
    book.rows = [old, one, other]  # it stands without figures of its own
    said = day_vat.split(_view(book), [old, one, other])
    assert "book VAT of 24 and bring 4 to" in said


def test_a_total_whose_content_was_not_kept_is_never_taken_for_equal(book) -> None:
    """A2, decided: not known, so refused, where such a one goes or comes. One
    that stays on both sides changes nothing."""
    old = _row(57, _NINTH, "107.50", "a", message=None)
    new = _new(57, _NINTH, "129", "c", figures=[_figure("9")])
    new.message = _taxed("A", "129", "9")
    book.rows, book.read = [old, new], True
    assert "number 57 of 2026-03-09 held was not kept" in day_vat.split(
        _view(book), [old, new]
    )
    old.mark = "after"  # told again: it stays
    assert day_vat.split(_view(book), [old, new]) == ""


def test_a_day_without_any_figure_is_entered_by_hand(book) -> None:
    old = _row(57, _NINTH, "107.50", "a", message=_taxed("A", "107.50", "7.50"))
    new = _new(57, _NINTH, "129", "c", message=_taxed("A", "129", "9"))
    book.rows, book.read = [old, new], True
    assert day_vat.split(_view(book), [old, new]) == ""


def test_a_left_out_carrier_is_not_entered_by_hand(book) -> None:
    """D-2357: A 107.50 carries 22.50 for itself and B 215. Both were taken out and
    came back with a second restore. Without A, B would book 15 in the ledger and
    bring nothing to the register; with A it is 22.50 in both."""
    a = _row(57, _NINTH, "107.50", "a", mark="after", figures=[_figure("22.50")])
    b = _row(58, _NINTH, "215", "b", mark="after")
    a.message, b.message = _taxed("A", "107.50", "7.50"), _taxed("B", "215", "15")
    a.entry_n = b.entry_n = 0
    book.rows, book.read = [a, b], True
    assert day_vat.split(_view(book), [a, b]) == ""
    a.counts = False
    assert "book VAT of 15 and bring 0 to" in day_vat.split(_view(book), [a, b])


@pytest.mark.parametrize("noted", [False, True])
def test_one_only_received_before_did_not_stand(book, monkeypatch, noted) -> None:
    """L1 (Codex 1): A 107.50 carries 22.50 for itself and B 215. Both were held
    through a first restore and never booked; both come again after the second. "No"
    to A: B would book 15 in the ledger and bring nothing to the register. Received
    is not standing. ``noted``: the rules had booked B as nothing, for the halves of
    its VAT cancel, and A carries its own 7.50: that stands and stays as it was."""
    a = _row(57, _NINTH, "107.50", "a", mark="after", figures=[_figure("22.50")])
    b = _row(58, _NINTH, "215", "b", mark="after")
    a.message, b.message = _taxed("A", "107.50", "7.50"), _taxed("B", "215", "15")
    if noted:
        a.figures = [_figure("7.50")]
        b.message["lines"].append(["role:output_tax_settled", "15", "0", [], []])
    a.held = b.held = totals_restore._LISTED
    book.rows, book.unbooked, book.read = [a, b], [a, b], True
    monkeypatch.setattr(totals_restore, "_books_nothing", lambda *x: noted)
    assert day_vat.split(_view(book), [a, b]) == ""
    a.counts, a.entry_n = False, 0  # never stood
    assert b.entry_n is None  # what was taken for "stood before"
    said = day_vat.split(_view(book), [a, b])
    if noted:
        assert said == ""
    else:
        assert "book VAT of 15 and bring 0 to" in said


def test_a_word_never_leaves_out_the_vat_of_a_booked_one(book, monkeypatch) -> None:
    """N1 (D-2397): USD 107.50 stands with VAT of 7.50 and is told again; its total of
    VAT only was never taken by the register. Naira 107.50 of that day comes as 129.
    "No" to the new total of VAT only is refused, and so is the press with it: the
    ledger would hold USD 7.50 and the register none. "No" to the invoice as well
    leaves nothing apart."""
    own, only = _dollars_and_vat(book, back=False)
    own.mark, only.vat_placed = "after", False
    old = _row(57, _NINTH, "107.50", "a", figures=[_figure("7.50")], vat_placed=True)
    old.message = _taxed("A", "107.50", "7.50")
    book.rows, book.read = [own, only, old], True
    new = _new(57, _NINTH, "129", "c", figures=[_figure("9")])
    new.message = _taxed("A2", "129", "9")
    _arrives(book, new)
    again = _new(4, _NINTH, "0", "v2", currency="USD", figures=[_figure("7.50")])
    again.message = {"lines": [], "members": []}
    _arrives(book, again)
    assert set(book.open()) == {"a", "c", "v2"}
    apart = "in USD that would count book VAT of 7.50 and bring 0 to"
    with pytest.raises(ConflictError, match=apart):
        _said(_view(book), again, False)
    assert set(book.open()) == {"a", "c", "v2"}  # the line stays: nothing is filed
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match=apart):  # its word is still on it here
        press(new, totals_restore.BOOK)
    assert not ran
    own.counts = False
    assert day_vat.split(_view(book), [own, again]) == ""


def test_a_new_dollar_invoice_never_comes_without_its_vat(book) -> None:
    """D-2357: USD 107.50 brings no figures; its 7.50 of VAT is on a total of VAT
    only, of the same day and currency."""
    dollar = {"currency": "USD"}
    invoice = _new(5, _NINTH, "107.50", "i", rate="1500", **dollar)
    invoice.message = _taxed("I", "107.50", "7.50")
    only = _new(6, _NINTH, "0", "v", figures=[_figure("7.50")], **dollar)
    only.message = {"lines": [], "members": []}
    book.rows, book.read = [invoice, only], True
    assert day_vat.split(_view(book), [invoice, only]) == ""
    only.counts = False
    said = day_vat.split(_view(book), [invoice, only])
    assert "in USD that would count book VAT of 7.50 and bring 0 to" in said


def test_a_word_on_a_foreign_document_is_for_that_one_alone(book) -> None:
    """A1 (D-2302): a lost dollar credit note T ties no naira total to it, nor
    the naira ones it, nor another dollar document of the day."""
    a, b = _day_of_two(book)
    dollar = {"currency": "USD", "rate": "1500"}
    credit = _row(3, _NINTH, "20", "t", message=_doc("T", amount="20"), **dollar)
    other = _row(4, _NINTH, "30", "u", message=_doc("U", amount="30"), **dollar)
    book.rows += [credit, other]
    said = _said(_view(book), credit, True)
    assert [one.told_id for one in said] == ["t"]
    assert credit.counts is True and (a.counts, b.counts, other.counts) == (None,) * 3
    view = _view(book)
    assert [view.asks(one) for one in (a, b, credit, other)] == [
        "out",
        "out",
        "",
        "out",
    ]
    assert {one.told_id for one in _said(view, a, True)} == {"a", "b"}


def test_yes_is_not_given_to_one_that_never_stood(book) -> None:
    """A3 (D-2305): after two restores 107.50 is booked and 129 never was, of
    other documents. "Yes" keeps the 107.50 alone, and is refused for the 129."""
    stood = _row(57, _NINTH, "107.50", "a", message=_doc("A", amount="107.50"))
    never = _row(58, _NINTH, "129", "c", message=_doc("C", amount="129"))
    never.held = totals_restore._LISTED
    book.rows, book.unbooked = [stood, never], [never]
    view = _view(book)
    with pytest.raises(ConflictError, match="never stood in the books"):
        _said(view, never, True)
    assert never.counts is None and stood.counts is None
    book.read = True
    assert [one.told_id for one in _said(_view(book), stood, True)] == ["a"]
    assert (stood.counts, never.counts) == (True, None)


def test_one_taken_out_before_may_still_get_a_yes(book) -> None:
    lost = _lost_57(book)
    lost.entry_n, book.read = 0, True
    _said(_view(book), lost, True)
    assert lost.counts is True and _view(book).asks(lost) == totals_restore.BOOK


def _one_line_two_amounts(book, monkeypatch) -> tuple:
    """USD 100 at 1,500 in the books; the sender now says it at 1,600. One foreign
    document, one identity, one line."""
    said = {"currency": "USD"}
    old = _row(4, _NINTH, "100", "a", rate="1500", message=_doc("I"), **said)
    new = _new(4, _NINTH, "100", "c", rate="1600", message=_doc("I"), **said)
    monkeypatch.setattr(
        totals_restore, "_identity", lambda *a: ("billing", "invoice", "i1")
    )
    line = SimpleNamespace(
        id="line", owner="billing", document_kind="invoice", document_id="i1"
    )
    old.listed = new.listed = "line"
    new.held = totals_restore._LISTED
    book.rows, book.read = [old, new], True
    book.lines["line"] = SimpleNamespace(
        id="line", reason="", settled_at=None, entry={}
    )
    return old, new, line


def test_a_line_of_two_totals_asks_which_one_is_meant(book, monkeypatch) -> None:
    """A3 (Codex 3)."""
    old, new, line = _one_line_two_amounts(book, monkeypatch)
    tenant = uuid4()
    offered = dict(totals_restore.two_on_a_line(_DB, tenant))
    assert set(offered) == {str(old.id), str(new.id)}
    assert offered[str(new.id)] == ("number 4 of 2026-03-09, USD 100 at 1600, told now")
    ctx = SimpleNamespace(db=_DB, tenant_id=tenant, actor_id="user:a")
    with pytest.raises(ConflictError, match="Choose which total") as asked:
        totals_flow.say(ctx, line, False, "wrong rate")
    assert "USD 100 at 1500, not told again" in str(asked.value)
    with pytest.raises(ConflictError, match="Choose which total"):
        totals_flow.say(ctx, line, False, "wrong rate", str(uuid4()))
    totals_flow.say(ctx, line, False, "wrong rate", str(new.id))
    assert new.counts is False and old.counts is None
    # the old one is still to go or to stay: their line stays open
    assert book.open() and _view(book).asks(old) == totals_restore.OUT
    totals_flow.say(ctx, line, True, "the old rate", str(old.id))
    assert old.counts is True and not book.open()


def test_a_word_in_one_currency_leaves_the_sums_of_another(book) -> None:
    a, _ = _day_of_two(book)
    euro = _row(5, _NINTH, "9", "e", currency="EUR", message=_doc("E", amount="9"))
    book.rows.append(euro)
    _said(_view(book), a, True)
    assert euro.counts is None


def test_a_new_total_ends_the_word_and_nothing_moves(book) -> None:
    a, b = _day_of_two(book)
    _said(_view(book), a, True)
    new = _new(59, _NINTH, "5", "c", message=_doc("C", amount="5"))
    _arrives(book, new)
    assert a.counts is None and b.counts is None and new.held
    assert set(book.open()) == {"a", "b", "c"}


def test_a_word_that_agrees_with_the_sender_is_not_kept(book) -> None:
    a, _ = _day_of_two(book)
    _said(_view(book), a, True)
    _said(_view(book), a, False)
    assert a.counts is None and a.counts_by == ""
    assert set(book.open()) == {"a", "b"}


def test_one_part_in_two_that_count_is_refused(book) -> None:
    lost = _lost_57(book)
    lost.message = _doc("a", "b", amount="250")
    _arrives(book, _new(57, _NINTH, "260", "c", message=_doc("b", amount="260")))
    with pytest.raises(ConflictError, match="both would count"):
        _said(_view(book), lost, True)


def test_told_again_ends_a_yes_and_lists_one_taken_out(book) -> None:
    lost = _lost_57(book)
    lost.counts, lost.counts_why = True, "typed again tomorrow"
    lost.mark = "after"
    totals_restore.back(_DB, uuid4(), lost)
    assert lost.counts is None and not book.open()
    lost.entry_n = 0  # taken out while it was gone
    totals_restore.back(_DB, uuid4(), lost)
    assert lost.held and "'Book again' books it" in book.open()["b"]


def test_told_again_after_a_no_stays_out_until_the_word_ends(book) -> None:
    lost = _lost_57(book)
    lost.counts, lost.entry_n, lost.mark = False, 0, "after"
    totals_restore.back(_DB, uuid4(), lost)
    assert lost.counts is False and not book.open()
    _said(_view(book), lost, True)  # as the sender says: the word is gone
    assert lost.counts is None and _view(book).asks(lost) == totals_restore.BOOK


def test_every_word_against_the_sender_is_a_money_line(book) -> None:
    a, b = _day_of_two(book)
    _said(_view(book), a, True)
    db = SimpleNamespace(scalars=lambda q: SimpleNamespace(all=lambda: [a, b]))
    lines = totals_restore.words_against(db, uuid4())
    assert len(lines) == 2 and lines[0][1:] == (_NINTH, Decimal("107.50"))
    assert "said by user:a on 2026-03-13, compared by telephone" in lines[0][0]


# -- no connection left -----------------------------------------------------


def test_with_no_connection_left_a_waiting_total_is_listed(book) -> None:
    lost = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)  # waits: not certain that #57 is lost
    assert new.held and not book.open()
    book.connected = False
    assert totals_restore.judge(_DB, uuid4()) == []
    lines = book.open()
    assert "no connection reads the sender any more" in lines["c"]
    assert "is not known. Say it first" in lines["b"]
    said = totals_restore.at_the_close(_DB, uuid4(), _NINTH)
    assert "'Does it count?' on its line" in said[lost.id]
    assert lost.replaced_by is None and new.held
    before = len(book.lines)
    totals_restore.judge(_DB, uuid4())
    assert len(book.lines) == before  # listed once


def test_a_connection_on_again_ends_the_line_and_it_is_booked(book) -> None:
    old = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)
    book.connected = False
    totals_restore.judge(_DB, uuid4())
    book.connected, old.mark = True, "after"  # on again, and both told
    assert totals_restore.judge(_DB, uuid4()) == [new]  # booked by the task
    assert (new.listed, new.held, old.replaced_by) == (None, "", None)
    assert not book.open() and totals_restore.held_back(_DB, uuid4()) == set()


def test_one_waiting_too_long_is_listed_and_judged_when_read(book) -> None:
    lost = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)
    totals_restore.judge(_DB, uuid4())
    assert not book.open()
    book.late = True
    totals_restore.judge(_DB, uuid4())
    assert "waited too long" in book.open()["c"]
    book.read, lost.mark = True, "after"  # the lists end: nothing was lost
    assert totals_restore.judge(_DB, uuid4()) == [new]


def test_the_wait_is_counted_from_the_restore() -> None:
    old = SimpleNamespace(received_at=datetime(2000, 1, 1, tzinfo=UTC))
    assert not totals_restore._waited(old, datetime.now(UTC), 2)
    assert totals_restore._waited(old, _CONFIRMED, 0)


# -- until compared, and after ----------------------------------------------


def test_until_compared_an_unknown_total_of_a_lost_day_waits(book) -> None:
    _lost_57(book)
    book.recovering = True
    late = _new(58, _EIGHTH, "10", "c")
    _arrives(book, late)
    ((told, reason),) = book.open().items()
    assert told == "c" and late.held and "compare it with the sender" in reason
    assert "Not told again so far: number 57 of 2026-03-09 (250)." in reason
    after = _new(59, date(2026, 3, 14), "10", "d")  # a day after the restore
    _arrives(book, after)
    assert after.held == ""


def test_until_compared_the_very_same_total_still_takes_its_place(book) -> None:
    _lost_57(book)
    book.recovering = True
    new = _new(57, _NINTH, "250", "c")
    _arrives(book, new)
    assert (new.booked_number, new.held) == (57, "") and not book.open()


@pytest.mark.parametrize(
    ("day", "more"),
    [
        (_EIGHTH, {"message": _doc("x")}),  # typed again under another day
        (_NINTH, {"rate": "1600", "message": _doc("y")}),  # another rate
    ],
)
def test_afterwards_a_shared_document_or_day_still_waits(book, day, more) -> None:
    lost = _lost_57(book)
    lost.message = _doc("x")
    book.read = True
    new = _new(58, day, "300", "c", **more)
    _arrives(book, new)
    assert new.held and {"b", "c"} == set(book.open())


# -- groups ------------------------------------------------------------------


def test_split_in_two_each_line_names_all_and_the_difference(book) -> None:
    lost = _lost_57(book)
    lost.message, book.read = _doc("a", "b", "gone", amount="250"), True
    _arrives(book, _new(58, _NINTH, "200", "c", message=_doc("a", amount="200")))
    _arrives(book, _new(59, _NINTH, "40", "d", message=_doc("b", amount="40")))
    lines = book.open()
    assert set(lines) == {"b", "c", "d"}
    for reason in lines.values():
        assert "number 58" in reason and "number 59" in reason
        assert "NGN receivable -10; NGN revenue 10" in reason
        assert "Only in the old: posting gone book" in reason


def test_two_days_joined_into_one_total_are_one_group(book) -> None:
    lost = _lost_57(book)
    lost.message = _doc("a", amount="250")
    book.rows.append(_row(55, _EIGHTH, "50", "z", message=_doc("b", amount="50")))
    book.read = True
    _arrives(book, _new(57, _NINTH, "300", "c", message=_doc("a", "b", amount="300")))
    reason = book.open()["c"]
    assert "number 55" in reason and "number 57 of 2026-03-09 (250" in reason
    assert "NGN receivable 0; NGN revenue 0" in reason
    assert set(book.open()) == {"b", "z", "c"}


def test_a_credit_inside_a_new_total_counts_the_right_way(book) -> None:
    _lost_57(book)
    book.read = True
    back = [
        ["role:revenue", "30", "0", [], []],
        ["role:receivable", "0", "30", [], []],
    ]
    message = {"lines": [*_lines("250"), *back]}
    _arrives(book, _new(58, _NINTH, "280", "c", message=message))
    assert "NGN receivable -30; NGN revenue 30" in book.open()["c"]


def test_another_rate_shows_in_the_books_currency(book) -> None:
    lost = _lost_57(book)
    lost.currency, lost.rate, book.read = "USD", "1500", True
    new = _new(57, _NINTH, "250", "c", currency="USD", rate="1600")
    new.amounts_fingerprint = "another"
    _arrives(book, new)
    reason = book.open()["c"]
    assert "USD receivable 0; USD revenue 0" in reason
    assert "USD receivable in the books' currency 25000" in reason
    assert "rate 1500" in reason and "rate 1600" in reason


def test_a_listed_line_is_written_again(book) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    before, made = book.open()["c"], len(book.lines)
    lost.mark, book.read = "after", True  # told again after all
    assert totals_restore.judge(_DB, uuid4()) == []
    assert new.held and set(book.open()) == {"c"} and len(book.lines) == made
    assert "not told again" in before and "not told again" not in book.open()["c"]


# -- Codex 5: only the same documents replace --------------------------------


def test_equal_amounts_of_other_documents_wait_for_a_person(book) -> None:
    """Sale A of 250 lost, another sale B of 250."""
    lost = _lost_57(book)
    lost.message, book.read = _doc("A", amount="250"), True
    other = _new(57, _NINTH, "250", "c", message=_doc("B", amount="250"))
    _arrives(book, other)
    assert other.held and other.booked_number is None and lost.replaced_by is None
    assert "same amounts, other documents" in book.open()["c"]
    assert len(totals_restore.held_back(_DB, uuid4())) == 2


def test_the_same_documents_under_another_number_take_the_place(book) -> None:
    lost = _lost_57(book)
    lost.message = _doc("A", "B", amount="250")
    again = _new(58, _NINTH, "250", "c", message=_doc("B", "A", amount="250"))
    _arrives(book, again)
    assert (again.total_id, again.booked_number, again.held) == ("b", 57, "")
    assert lost.replaced_by == again.id


def _second_restore(monkeypatch) -> None:
    """Confirmed again on 12 April: everything received until now is old."""
    monkeypatch.setattr(
        totals_restore,
        "present_mark",
        lambda *a: ("third", datetime(2026, 4, 12, tzinfo=UTC)),
    )


def test_two_restores_with_the_same_total_take_its_place_each_time(
    book, monkeypatch
) -> None:
    _lost_57(book)
    second = _new(57, _NINTH, "250", "c")
    _arrives(book, second)
    _second_restore(monkeypatch)
    third = _row(
        57, _NINTH, "250", "d", mark="third", came=datetime(2026, 4, 13, tzinfo=UTC)
    )
    book.rows.append(third)
    totals_restore.arrived(
        _DB, uuid4(), third, "sub", "third", datetime(2026, 4, 12, tzinfo=UTC)
    )
    assert (third.total_id, third.booked_number, third.held) == ("b", 57, "")
    assert second.replaced_by == third.id and not book.open()


def test_two_vat_only_totals_of_the_same_amount_both_wait_for_a_person(book) -> None:
    lost = _lost_57(book)
    lost.message, lost.figures = {"lines": []}, [_figure("17")]
    lost.vat_placed = True
    new = _new(57, _NINTH, "250", "c", message={"lines": []}, figures=[_figure("17")])
    _arrives(book, new)
    assert new.held and new.booked_number is None and lost.replaced_by is None
    assert set(book.open()) == {"b", "c"}


def test_a_payment_touches_the_total_of_what_it_pays_off() -> None:
    sale = SimpleNamespace(
        day=_EIGHTH,
        message={"owner": "billing", "members": [["billing", "invoice", "i1", ""]]},
    )
    payment = SimpleNamespace(
        day=_NINTH,
        message={
            "owner": "billing",
            "members": [["billing", "payment", "p1", ""]],
            "settles": [[0, "billing", "invoice", "i1"]],
        },
    )
    credit = SimpleNamespace(
        day=_NINTH,
        message={"owner": "billing", "members": [], "undoes": ["invoice", "i2"]},
    )
    assert totals_restore._overlaps(sale, payment)
    assert not totals_restore._overlaps(sale, credit)


def test_a_reversal_made_again_names_new_numbers_and_is_the_same_total() -> None:
    """takes_back says which totals held what is taken back, by number; the
    reversal's documents, amounts and VAT say it is the same one."""
    said = {
        "owner": "billing",
        "day": "2026-03-09",
        "currency": "NGN",
        "lines": _lines("10"),
        "members": [["billing", "posting", "i1", "end"]],
    }
    before = {**said, "number": 57, "takes_back": [56]}
    again = {**said, "number": 41, "takes_back": [40]}
    assert control_figures.amounts_fingerprint(before) is not None
    assert control_figures.amounts_fingerprint(
        before
    ) == control_figures.amounts_fingerprint(again)
    old = SimpleNamespace(message=before, figures=None, amounts_fingerprint="a")
    new = SimpleNamespace(message=again, figures=None, amounts_fingerprint="b")
    assert totals_restore._same_documents(new, old)
    sale = {**said, "members": [["billing", "posting", "i1", "book"]]}
    assert totals_restore._overlaps(
        SimpleNamespace(day=_EIGHTH, message=sale),
        SimpleNamespace(day=_NINTH, message=said),
    )


@pytest.mark.parametrize("restored", [False, True])
def test_told_again_with_the_word_for_a_closed_month_is_one_receipt(
    monkeypatch, restored
) -> None:
    held: list = []
    monkeypatch.setattr(control_figures, "ARRIVED", [])
    monkeypatch.setattr(
        control_figures,
        "confirmed_since",
        lambda *a: _CONFIRMED if restored and held else None,
    )
    db = SimpleNamespace(
        scalar=lambda q: held[-1] if held else None,
        add=held.append,
        flush=lambda: None,
    )
    tenant, connection = uuid4(), uuid4()
    said = {
        "number": 57,
        "owner": "billing",
        "day": "2026-03-09",
        "currency": "NGN",
        "lines": [],
        "members": [["billing", "posting", "x", "book"]],
    }

    def told(record, mark) -> object:
        payload = {
            "id": "c",
            "record": record,
            "source_application": "sub",
            "restore": mark,
        }
        return control_figures.note_total(
            db,
            SimpleNamespace(
                tenant_id=tenant, installation_id=connection, payload=payload
            ),
        )

    first = told(said, "")
    first.received_at = _BEFORE
    again = told({**said, "may_post_later": True}, "after" if restored else "")
    assert again is first and len(held) == 1
    assert first.mark == ("after" if restored else "")
    with_word = {**said, "may_post_later": True}
    assert control_figures.amounts_fingerprint(with_word) == first.amounts_fingerprint
    assert totals_restore._same_message(
        SimpleNamespace(message=with_word), SimpleNamespace(message=said)
    )


# -- what a press does, and who may ------------------------------------------


def _pressed(book, monkeypatch, *, needed=True):
    """`put_right` over the real plan. What it would post is collected, and the
    made-up books follow it, for the press looks at them once more."""
    ran: list = []

    def run(ctx, calls) -> None:
        ran.extend(calls)
        for command, value, _ in calls:
            for row in book.rows:
                if row.id in value.receipts:
                    row.entry_n = 0 if command is TAKEN_OUT else value.entry_n
                    if command is RESTORED:
                        book.came.add(row.total_id)

    def placed(db, tenant_id, row, now) -> str:
        if row.figures:
            row.vat_placed = True
            book.came.add(row.total_id)
        return ""

    monkeypatch.setattr(totals_flow, "take_out", lambda *a: "")
    monkeypatch.setattr(totals_flow, "put_in", placed)
    monkeypatch.setattr(
        totals_flow,
        "_taken_out",
        lambda view, row: TakenOut(
            row.id, "billing", "total", row.id, 1, (row.id,), (), _NINTH, "gone"
        ),
    )
    monkeypatch.setattr(
        totals_flow,
        "_booked",
        lambda view, row, out: RestoredBooking(
            "billing", "total", row.id, None, _NINTH, 2, (row.id,)
        ),
    )
    monkeypatch.setattr(
        totals_flow, "_with_payments", lambda view, outs, books: list(books)
    )
    monkeypatch.setattr(totals_flow, "lock_together", lambda ctx, calls: None)
    monkeypatch.setattr(totals_flow, "run_together", run)
    if not needed:
        monkeypatch.setattr(totals_flow, "confirm_worked", lambda *a, **k: None)
    monkeypatch.setattr(totals_flow.ledger, "person_only", lambda db: None)
    monkeypatch.setattr(
        totals_restore,
        "of_line",
        lambda db, tenant_id, line, **how: (_view(book), line.row),
    )
    ctx = SimpleNamespace(db=_DB, tenant_id=uuid4(), key="k", actor_id="user:a")
    return ran, lambda row, button: totals_flow.put_right(
        ctx, SimpleNamespace(id=uuid4(), row=row), button
    )


def test_a_press_nobody_was_shown_is_refused(book, monkeypatch) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    ran, press = _pressed(book, monkeypatch)
    with pytest.raises(ConflictError) as refused:
        press(lost, totals_restore.OUT)
    assert refused.value.code == "not_shown" and not ran
    assert new.held and lost.entry_n is None


def test_no_job_or_rule_reaches_a_press_or_a_word() -> None:
    """A10, D-2299: also where only VAT would move and no command runs."""
    ctx = SimpleNamespace(
        db=SimpleNamespace(info={}), tenant_id=uuid4(), key="k", actor_id="job:a"
    )
    line = SimpleNamespace(id=uuid4())
    with pytest.raises(ConflictError, match="by a person only"):
        totals_flow.put_right(ctx, line, totals_restore.OUT)
    with pytest.raises(ConflictError, match="by a person only"):
        book_again.does_it_count(ctx, str(line.id), {"counts": "yes", "why": "x"})


def test_a_word_that_ends_by_itself_is_written_once(book) -> None:
    """A10, D-2296: "yes" on 250 for a while, then the sender tells it again."""
    lost = _lost_57(book)
    book.read = True
    _said(_view(book), lost, True)
    assert lost.counts is True and not _HISTORY
    who, why = lost.counts_by, lost.counts_why
    lost.mark = "after"
    totals_restore.back(_DB, uuid4(), lost)
    totals_restore.back(_DB, uuid4(), lost)
    (said,) = _HISTORY
    assert (said.action, said.actor_type) == ("booking.total_word_ended", "system")
    details = said.details
    assert details["total"] == totals_restore.named(lost)
    assert (details["counts"], details["by"], details["why"]) == ("yes", who, why)
    assert lost.counts is None


def test_one_press_does_the_whole_group_out_before_in(book, monkeypatch) -> None:
    lost = _lost_57(book)
    new = _new(57, _NINTH, "260", "c")
    _arrives(book, new)
    ran, press = _pressed(book, monkeypatch, needed=False)
    press(new, totals_restore.BOOK)
    assert [command for command, _, _ in ran] == [TAKEN_OUT, RESTORED]
    assert lost.entry_n == 0 and new.held == ""
    (said,) = _HISTORY
    assert said.action == "booking.totals_put_right"
    assert said.details["out"] == [totals_restore.named(lost)]
    assert said.details["book"] == [totals_restore.named(new)]


def _sale_and_reversal(book) -> tuple:
    """100 of number 2 on Monday, taken back by number 3 on Tuesday, both booked.
    Only the reversal is told again: clean, of another day, so not looked at."""
    sale = _row(2, _EIGHTH, "100", "sale", message=_doc("S", amount="100"))
    back = _row(3, _NINTH, "100", "back", mark="after")
    back.message = {
        "lines": [[role, c, d, *more] for role, d, c, *more in _lines("100")],
        "members": [["billing", "posting", "S", "end"]],
        "takes_back": [2],
    }
    book.rows, book.elsewhere, book.read = [sale], [back], True
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"sale"}
    return sale, back


def test_a_reversal_of_another_day_stops_its_sale(book, monkeypatch) -> None:
    """K5 (Codex 2): without the sale the reversal alone would leave -100."""
    sale, back = _sale_and_reversal(book)
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="Number 3 of 2026-03-09 .* takes back nu"):
        press(sale, totals_restore.OUT)
    assert not ran and sale.entry_n is None
    book.unbooked = [back]  # it doesn't stand: nothing is left alone
    press(sale, totals_restore.OUT)
    assert [command for command, _, _ in ran] == [TAKEN_OUT]


def test_a_number_used_twice_names_its_sale_by_the_document(book, monkeypatch) -> None:
    """K5: the restored sender used number 2 again for another sale. The reversal
    still keeps the first one; one of the second sale keeps nothing of the first."""
    sale, back = _sale_and_reversal(book)
    second = _new(2, date(2026, 3, 12), "50", "second", message=_doc("T", amount="50"))
    book.elsewhere.append(second)
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="takes back number 2 of 2026-03-08"):
        press(sale, totals_restore.OUT)
    back.message["members"] = [["billing", "posting", "T", "end"]]
    press(sale, totals_restore.OUT)
    assert [command for command, _, _ in ran] == [TAKEN_OUT]
    assert sale.entry_n == 0 and back.entry_n is None


def test_the_same_sale_in_another_total_keeps_its_reversal(book, monkeypatch) -> None:
    """The sale of 100 is told again in one total with another of 20: the old one
    goes and the new one comes, and the reversal still has its sale."""
    sale, _ = _sale_and_reversal(book)
    new = _new(4, _EIGHTH, "120", "both", message=_doc("S", "U", amount="120"))
    _arrives(book, new)
    assert set(book.open()) == {"sale", "both"}
    ran, press = _pressed(book, monkeypatch, needed=False)
    press(sale, totals_restore.OUT)
    assert [command for command, _, _ in ran] == [TAKEN_OUT, RESTORED]


def _reversal(number, told, *documents, amount, **more):
    """What takes back ``amount`` of these documents."""
    back = _new(number, _NINTH, amount, told, **more)
    back.message = {
        "lines": [[role, c, d, *more] for role, d, c, *more in _lines(amount)],
        "members": [["billing", "posting", one, "end"] for one in documents],
        "takes_back": [2],
    }
    return back


def test_a_sale_that_moved_to_another_total_never_goes_alone(book, monkeypatch) -> None:
    """L2 (Codex 2): #2 of 100 became #4 of 120, and #3, which takes the 100 back,
    still names #2. #4 is lost: without it -100 would stand. No search by number
    finds it."""
    moved = _row(4, _EIGHTH, "120", "both", message=_doc("S", "U", amount="120"))
    old = _row(2, _EIGHTH, "100", "sale", message=_doc("S", amount="100"), entry_n=0)
    back = _reversal(3, "back", "S", amount="100", received_at=_BEFORE)
    book.rows, book.elsewhere, book.read = [old, moved], [back], True
    totals_restore.judge(_DB, uuid4())
    assert set(book.open()) == {"both"}
    view = _view(book)
    assert totals_restore.left_without_its_sale(view, [moved], []) == ""
    _, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(
        ConflictError,
        match="Nothing was done. Number 3 of .* document S, sold in number 4 of",
    ):
        press(moved, totals_restore.OUT)
    assert not _HISTORY  # refused before the press is written down


def _two_sales_one_left(book) -> tuple:
    """100 and 200 of number 2 and their reversal of 300 were taken out. The sender
    has only the 100, under number 2 again, and the reversal of both."""
    gone = _row(2, _EIGHTH, "300", "sales", entry_n=0)
    gone.message = _doc("A", "B", amount="300")
    left = _row(2, _EIGHTH, "100", "left", mark="after")
    left.message = _doc("A", amount="100")
    back = _reversal(3, "back", "A", "B", amount="300", entry_n=0)
    back.held = totals_restore._LISTED
    book.rows, book.read = [gone, left, back], True
    return gone, left, back


def test_a_reversal_of_two_sales_never_stands_on_one(book, monkeypatch) -> None:
    """L2 (Codex 3): 300 against 100. That the numbers match is not enough."""
    gone, left, back = _two_sales_one_left(book)
    monkeypatch.setattr(totals_restore, "taken_back", lambda *a: [(2, left)])
    totals_restore.judge(_DB, uuid4())
    assert "back" in book.open()
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="take back document B, sold in number 2"):
        press(back, totals_restore.BOOK)
    assert [command for command, _, _ in ran] == [RESTORED]  # undone with the save

    # with the second sale in the books the same reversal comes in
    other = _row(5, date(2026, 3, 7), "200", "other", message=_doc("B", amount="200"))
    book.elsewhere = [other]
    back.entry_n, back.held = 0, totals_restore._LISTED
    book.came.clear()
    press(back, totals_restore.BOOK)
    assert back.entry_n == 2 and back.held == ""


@pytest.mark.parametrize("sold", ["before these books", "in one not kept"])
def test_a_reversal_of_a_sale_that_is_not_known_here_stands(book, sold) -> None:
    """No total here ever sold document S: it was sold before these books. Or number
    2 is here without its content, and only a later one says S."""
    back = _reversal(3, "back", "S", amount="100", received_at=_BEFORE)
    book.rows = [back]
    if sold == "in one not kept":
        old = _row(2, _EIGHTH, "100", "old", message=None)
        later = _new(2, _EIGHTH, "100", "later", message=_doc("S", amount="100"))
        book.rows += [old, later]
    assert after_press.without_a_sale(totals_restore, _DB, uuid4(), [back]) == ""


def test_another_applications_old_total_excuses_nothing(book) -> None:
    """N2 (Codex 1): number 2 held A 100 and B 200 and is now A alone; number 3 takes
    back both. An old number 2 of another application, without its content, excuses
    nothing. Nor does one of the same application (P2): here a number 2 did sell B."""
    _, _, back = _two_sales_one_left(book)
    back.entry_n, back.held, book.unbooked = None, "", []
    old = _row(2, _EIGHTH, "50", "old", message=None, application="academy")
    book.elsewhere = [old]

    def asked() -> str:
        return after_press.one_booked(totals_restore, _DB, uuid4(), back)

    book.came.add("back")  # it has just been booked
    assert "take back document B, sold in number 2" in asked()
    old.application = "sub"
    assert "take back document B, sold in number 2" in asked()


def test_a_total_not_kept_excuses_only_what_nothing_here_sold(book) -> None:
    """P2 (Codex 3): number 1 held C 50 and its content was not kept. Number 2 loses B
    200, and number 3 takes back 350 against 150. C may have been in number 1, B was
    in number 2: refused. Of A and C alone nothing speaks against it."""
    gone, _, back = _two_sales_one_left(book)
    back.message = _reversal(3, "back", "A", "B", "C", amount="350").message
    back.message["takes_back"] = [1, 2]
    back.entry_n, back.held = None, ""
    book.rows.append(_row(1, _EIGHTH, "50", "old", message=None))

    def asked() -> str:
        return after_press.one_booked(totals_restore, _DB, uuid4(), back)

    book.came.add("back")  # it has just been booked
    assert "take back document B, sold in number 2" in asked()
    back.message = _reversal(3, "back", "A", "C", amount="150").message
    back.message["takes_back"] = [1, 2]
    assert asked() == ""


@pytest.mark.parametrize(
    ("names", "refused"), [([2], True), ([1, 2], False), ([], False)]
)
def test_a_sale_the_named_total_never_held_is_no_old_sale(book, names, refused) -> None:
    """N2 (D-2393): number 3 takes back A and B. Number 2, which it names, is here and
    only ever held A: B was not sold before these books, or number 1, which is not
    here, would be named too. One that names nothing is not judged."""
    sale = _row(2, _EIGHTH, "100", "sale", message=_doc("A", amount="100"))
    back = _reversal(3, "back", "A", "B", amount="300", received_at=_BEFORE)
    back.message["takes_back"] = names
    book.rows = [sale, back]
    said = after_press.one_booked(totals_restore, _DB, uuid4(), back)
    assert ("document B, which no total here ever sold: number 2, w" in said) is refused
    assert bool(said) is refused


def test_a_sale_told_again_under_another_number_is_its_sale(book) -> None:
    """N2: number 2 is here with A alone, and the sender says B in number 7 now, which
    stands: the reversal that still names number 2 stays."""
    sale = _row(2, _EIGHTH, "100", "sale", message=_doc("A", amount="100"))
    moved = _row(7, _EIGHTH, "200", "moved", message=_doc("B", amount="200"))
    back = _reversal(3, "back", "A", "B", amount="300", received_at=_BEFORE)
    book.rows = [sale, back, moved]
    assert after_press.one_booked(totals_restore, _DB, uuid4(), back) == ""
    book.unbooked = [moved]
    said = after_press.one_booked(totals_restore, _DB, uuid4(), back)
    assert "take back document B, sold in number 7" in said


def test_a_reversal_told_twice_takes_back_once(book) -> None:
    """Two reversals of one sale stand under two ids; one may, two may not."""
    sale = _row(2, _EIGHTH, "100", "sale", message=_doc("S", amount="100"))
    first = _reversal(3, "one", "S", amount="100", received_at=_BEFORE)
    second = _reversal(4, "two", "S", amount="100", received_at=_BEFORE)
    book.rows = [sale, first]
    assert after_press.one_booked(totals_restore, _DB, uuid4(), first) == ""
    book.rows.append(second)
    said = after_press.one_booked(totals_restore, _DB, uuid4(), second)
    assert "take back document S more than once" in said


def _stands_apart(book, *moved) -> after_press.DayVat:
    (found,) = after_press.vat_of_days(
        totals_restore, _DB, uuid4(), "sub", moved
    ).values()
    return found


def test_an_ordinary_press_with_vat_passes_what_stands(book, monkeypatch) -> None:
    """107.50 with 7.50 becomes 129 with 9: whole before, whole after."""
    old = _row(57, _NINTH, "107.50", "a", figures=[_figure("7.50")], vat_placed=True)
    old.message = _taxed("A", "107.50", "7.50")
    book.rows, book.read = [old], True
    new = _new(57, _NINTH, "129", "c", figures=[_figure("9")])
    new.message = _taxed("A2", "129", "9")
    _arrives(book, new)
    was = _stands_apart(book, new)
    assert (was.ledger, was.register) == (Decimal("7.50"), Decimal("7.50"))
    _, press = _pressed(book, monkeypatch, needed=False)
    press(new, totals_restore.BOOK)
    now = _stands_apart(book, new)
    assert now.ledger == now.register == Decimal("9") and not now.waiting
    assert [one.action for one in _HISTORY] == ["booking.totals_put_right"]


def test_a_day_the_sender_told_apart_passes_as_it_was(book) -> None:
    """107.50 with 2.50 of its 7.50 becomes 129 with 4 of its 9: 5 apart, before and
    after. With 3 of the 9 it is 6 and refused."""
    old = _row(57, _NINTH, "107.50", "a", figures=[_figure("2.50")], vat_placed=True)
    old.message = _taxed("A", "107.50", "7.50")
    new = _new(57, _NINTH, "129", "c", figures=[_figure("4")])
    new.message = _taxed("A", "129", "9")
    book.rows = [old, new]
    before = after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old, new])
    old.entry_n, new.vat_placed = 0, True
    book.came.add("c")
    after = after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old, new])
    assert after_press.vat_apart(before, after) == ""
    new.figures = [_figure("3")]
    after = after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old, new])
    assert "book VAT of NGN 9 and have 3 in the VAT register" in (
        after_press.vat_apart(before, after)
    )


@pytest.mark.parametrize("carrier", ["in", "refused", "left out"])
def test_a_first_booking_is_as_whole_as_it_was_told(book, carrier) -> None:
    """Nothing of the day stood. 129 brings 4 of its 24 for itself and 215: told so,
    booked so. Not where the other one is still refused, or a person left it out."""
    one = _new(60, _NINTH, "129", "c", figures=[_figure("4")])
    other = _new(61, _NINTH, "215", "d")
    one.message, other.message = _taxed("C", "129", "9"), _taxed("D", "215", "15")
    book.rows = [one, other]
    before = after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [one, other])
    book.came.add("d")
    if carrier == "in":
        book.came.add("c")
        one.vat_placed = True
    elif carrier == "left out":
        one.counts = False
    after = after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [one, other])
    said = after_press.vat_apart(before, after)
    if carrier == "in":
        assert said == ""
    elif carrier == "refused":
        assert "Not all of that day is in: number 60 of 2026-03-09." in said
    else:
        assert "let the totals of that day go or stay together" in said


def test_vat_entered_by_hand_and_a_company_without_tax_are_not_compared(
    book, monkeypatch
) -> None:
    old = _row(57, _NINTH, "107.50", "a", message=_taxed("A", "107.50", "7.50"))
    book.rows = [old]
    assert after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old]) == {}
    old.figures = [_figure("7.50")]
    assert after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old])
    monkeypatch.setattr(after_press, "tax_register", lambda: None)
    assert after_press.vat_of_days(totals_restore, _DB, uuid4(), "sub", [old]) == {}


def _apart(book, first=_EIGHTH, last=_NINTH) -> list:
    return after_press.days_apart(totals_restore, _DB, uuid4(), first, last)


def test_the_close_names_a_day_whose_vat_stands_apart(book, monkeypatch) -> None:
    """D-2407: 107.50 with 7.50 in both halves says nothing. With 2.50 of it in the
    register the day is named with both amounts, in its own month only."""
    one = _row(57, _NINTH, "107.50", "a", figures=[_figure("7.50")], vat_placed=True)
    one.message = _taxed("A", "107.50", "7.50")
    book.rows = [one]
    assert _apart(book) == []
    one.figures = [_figure("2.50")]
    (found,) = _apart(book)
    assert found.record == (
        "daily totals of sub, 2026-03-09, NGN: VAT 7.50 in the ledger, 2.50 in the "
        "VAT register"
    )
    assert found.amount == Decimal("5.00") and found.since == _NINTH
    assert found.key.endswith("7.5/2.5")  # 12.50 and 7.50 are 5 apart as well
    assert _apart(book, last=_EIGHTH) == []
    monkeypatch.setattr(after_press, "tax_register", lambda: None)
    assert _apart(book) == []


def test_the_close_asks_the_entry_and_not_the_message(book) -> None:
    """D-2478: the message and the register say 7.50, the entry has it on another
    account."""
    one = _row(57, _NINTH, "107.50", "a", figures=[_figure("7.50")], vat_placed=True)
    one.message = _taxed("A", "107.50", "7.50")
    book.rows, book.on_another = [one], {one.total_id: Decimal("7.50")}
    (found,) = _apart(book)
    assert "VAT 0.00 in the ledger, 7.50 in the VAT register" in found.record
    assert (
        "not set for VAT now. Changed on purpose: close with a reason" in found.record
    )
    assert found.amount == Decimal("-7.50")


@pytest.mark.parametrize("waits", ["refused", "held", "vat"])
def test_a_day_of_which_a_total_waits_is_not_named_apart(book, waits) -> None:
    """What is not booked is said by itself, not a second time as a difference."""
    one = _row(57, _NINTH, "107.50", "a", figures=[_figure("2.50")], vat_placed=True)
    one.message = _taxed("A", "107.50", "7.50")
    other = _row(58, _NINTH, "215", "b", message=_taxed("B", "215", "15"))
    book.rows = [one, other]
    if waits == "refused":
        book.unbooked = [other]
    elif waits == "held":
        other.entry_n, other.held = 0, totals_restore._LISTED
    else:
        other.figures = [_figure("15")]
    assert _apart(book) == []


def test_a_day_whose_content_was_not_kept_is_never_taken_for_equal(book) -> None:
    one = _row(57, _NINTH, "107.50", "a", figures=[_figure("7.50")], vat_placed=True)
    one.message = _taxed("A", "107.50", "7.50")
    book.rows = [one, _row(58, _NINTH, "50", "old", message=None)]
    (found,) = _apart(book)
    assert "what one of them held was not kept" in found.record


def test_a_connection_without_an_application_is_compared_by_itself(book) -> None:
    """Two connections that name no application: 5 apart one way and 5 the other are
    two days, never one that is whole."""
    book.rows = []
    for number, tax, sender in ((1, "2.50", "s"), (1, "12.50", "t")):
        one = _row(number, _NINTH, "107.50", sender, sender=sender, application=None)
        one.message = _taxed(sender, "107.50", "7.50")
        one.figures, one.vat_placed = [_figure(tax)], True
        book.rows.append(one)
    assert [one.amount for one in _apart(book)] == [Decimal("5.00"), Decimal("-5.00")]


def test_one_whose_state_is_not_known_stops_the_press(book, monkeypatch) -> None:
    lost = _lost_57(book)
    new = _new(58, _NINTH, "260", "c")
    _arrives(book, new)
    book.connected = False
    totals_restore.judge(_DB, uuid4())
    ran, press = _pressed(book, monkeypatch, needed=False)
    with pytest.raises(ConflictError, match="Say it first with 'Does it count"):
        press(lost, totals_restore.BOOK)
    assert not ran


def test_both_commands_are_a_persons_with_the_right_to_post() -> None:
    for command in (TAKEN_OUT, RESTORED):
        assert command.permission == "accounting.journal.post"
        assert command.person_only


def test_every_command_that_books_declares_what_the_ledger_writes() -> None:
    """The guard refuses a table the running command did not declare: a foreign
    payment on the opening balance, or one that names nothing it pays off; the
    first line of a department a dimension follows."""
    kept = {AccountingDimensionValue, OpeningUse, UnsettledPayment}
    for command in (TOTAL, KEPT, AGAIN, AGAIN_BY_ITSELF, RESTORED):
        assert kept <= set(command.writes), command.name


def test_the_old_roads_are_gone_and_both_buttons_show_first() -> None:
    (refused,) = (
        one for one in accounting.lists if one.code == "accounting.journal_refused"
    )
    buttons = {one.code: one for one in refused.actions}
    assert not {"settled_by_entry", "post_difference"} & set(buttons)
    for code in ("book_again", "take_out"):
        assert buttons[code].works_out is not None
        assert buttons[code].permission == "accounting.journal.post"


def test_the_month_button_takes_the_companys_turn_before_the_month() -> None:
    """A7: as the four beside it, or it holds December while a restore waits."""
    buttons = [one for declared in accounting.lists for one in declared.actions or ()]
    of_turn = {one.code for one in buttons if one.first is book_again.turn}
    assert of_turn == {
        "book_waiting",
        "book_again",
        "take_out",
        "does_it_count",
        "paid_in_opening",
    }


def test_the_same_total_moved_to_another_day_is_not_taken_in(monkeypatch) -> None:
    """D-2303: under its own id with other content it is refused, also when it is
    told again after a restore."""
    kept = _row(57, _NINTH, "250", "c", fingerprint="as first told", documents=0)
    monkeypatch.setattr(control_figures, "confirmed_since", lambda *a: _CONFIRMED)
    monkeypatch.setattr(control_figures, "restored_turn", lambda *a, **k: True)
    monkeypatch.setattr(control_figures, "BACK", [])
    said = {
        "number": 57,
        "owner": "billing",
        "day": "2026-03-08",
        "currency": "NGN",
        "lines": [],
        "members": [],
    }
    payload = {
        "id": "c",
        "record": said,
        "source_application": "sub",
        "restore": "later",
    }
    record = SimpleNamespace(
        tenant_id=uuid4(), installation_id=uuid4(), payload=payload
    )
    db = SimpleNamespace(scalar=lambda q: kept, flush=lambda: None)
    with pytest.raises(ValueError, match="differs in the day"):
        control_figures.note_total(db, record)
    assert kept.day == _NINTH and kept.booked_number is None


# -- one that can't be read (D-2491) -------------------------------------------

_NO_WORD = "may_post_later of a daily total is no yes or no"


def _one_unread(book) -> tuple:
    """250 of the 9th is now 260 and can't be read; 100 of the 8th is now 110."""
    old, lost = _row(56, _EIGHTH, "100", "a"), _row(57, _NINTH, "250", "b")
    book.rows, book.read = [old, lost], True
    book.unread["c"] = _NO_WORD
    bad = _new(57, _NINTH, "260", "c", figures=["not", ["figures"]])
    _arrives(book, bad)
    _arrives(book, _new(56, _EIGHTH, "110", "d"))
    return lost, bad


def test_one_that_cannot_be_read_is_listed_and_the_others_too(book) -> None:
    """D-2491: what it holds is in no sum, and the lines of the other day are as
    without it."""
    lost, bad = _one_unread(book)
    assert totals_restore.judge(_DB, uuid4()) == []
    lines = book.open()
    assert set(lines) == {"a", "b", "c", "d"}
    assert f"It can't be read here: {_NO_WORD}." in lines["c"]
    assert "(260, VAT can't be read; 1 documents" in lines["b"]
    assert "'Take out' takes its entry" in lines["b"]
    assert "NGN amount 10; NGN VAT 0" in lines["b"]
    assert book.lines[bad.listed].entry is None
    assert "NGN receivable 10; NGN revenue -10; NGN VAT 0" in lines["d"]
    said = totals_restore.at_the_close(_DB, uuid4(), _NINTH)
    assert said[bad.id].endswith(f"counts and can't be read here: {_NO_WORD}")
    assert "'Take out'" in said[lost.id]


def test_neither_line_of_its_group_is_pressed(book, monkeypatch) -> None:
    lost, bad = _one_unread(book)
    ran, press = _pressed(book, monkeypatch, needed=False)
    for row, button in ((lost, totals_restore.OUT), (bad, totals_restore.BOOK)):
        with pytest.raises(ConflictError, match=f"read here: {_NO_WORD}"):
            press(row, button)
    assert not ran and lost.entry_n is None


def test_left_out_by_a_person_it_asks_nothing_more(book) -> None:
    """The one that stood stays by the other word; nothing is open of that day."""
    lost, bad = _one_unread(book)
    _said(_view(book), bad, False)
    assert set(book.open()) == {"a", "b", "d"} and bad.entry_n == 0
    _said(_view(book), lost, True)
    assert set(book.open()) == {"a", "d"} and lost.counts is True


def test_an_update_that_reads_it_gives_it_its_own_line(book) -> None:
    _, bad = _one_unread(book)
    first = bad.listed
    book.unread.clear()
    bad.figures = None
    totals_restore.judge(_DB, uuid4())
    assert bad.listed != first and book.lines[first].settled_at is not None
    assert book.lines[bad.listed].entry is not None
    assert "'Book again' books it, with everything" in book.open()["c"]
    second = bad.listed
    totals_restore.judge(_DB, uuid4())
    assert bad.listed == second


@pytest.mark.parametrize(
    "said",
    [
        {"members": "posting", "settles": 4, "undoes": "x", "document": [1]},
        {"members": [["billing"], 7], "settles": [[0, "billing"]], "undoes": []},
        {"members": None, "settles": None, "undoes": {}, "takes_back": "12"},
    ],
)
def test_what_has_another_shape_says_no_document(said) -> None:
    row = _new(1, _NINTH, "10", "a", message={"owner": "billing", **said}, figures=7)
    assert totals_restore._documents_of(row) == set()
    assert totals_restore._documents_with(row.message, "book") == set()
    assert totals_restore._vat_figures(row) == [] and after_press._numbers(row) == set()
