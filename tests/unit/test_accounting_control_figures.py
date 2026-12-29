"""The control figure against the books: each fault planted, and what shows."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import commands, exceptions, solved_findings
from dotmac_accounting import control_figures as figures
from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.models import MoneyFindingSolved
from dotmac_kernel.money_checks import MoneyRow
from dotmac_kernel.testing.stand_ins import stand_in

_TAX = "role:output_tax_settled"


def _total(number: int, amount: str = "10", currency: str = "NGN") -> dict:
    return {
        "number": number,
        "owner": "billing",
        "day": "2026-06-01",
        "currency": currency,
        "rate": None,
        "lines": [
            ["role:receivable", amount, "0", [], []],
            [_TAX, "0", "1", [], [["tax_code_id", "vat"]]],
        ],
    }


def _moved(amount: str = "10", currency: str = "NGN", keys=()) -> list:
    return [
        ["billing", currency, "role:receivable", list(keys), 1, amount, "0"],
        ["billing", currency, _TAX, [["tax_code_id", "vat"]], 1, "0", "1"],
    ]


def _row(number, totals=(), moved=(), owed="0", tax="0", currency="NGN", **more):
    content = {
        "number": number,
        "owner": "billing",
        "day": f"2026-06-0{number}",
        "totals": list(totals),
        "moved": list(moved),
        "owed": [[currency, owed, "0", "0"]],
        "tax": [[currency, "tax_code_id", "vat", tax, "0"]],
        "without_order": [],
        "documents": [],
        "receivable_role": "receivable",
        "tax_roles": ["output_tax_unsettled", "output_tax_settled"],
        **more,
    }
    return SimpleNamespace(
        number=number, content=content, received_at=datetime.now(UTC)
    )


def _as_sent(totals):
    """A stand-in for the journal read: each entry holds what its total said."""

    def read(db, tenant_id, content, journals):
        sums: dict = {}
        for total in totals.values():
            if str(total.journal_id) not in journals:
                continue
            for name, debit, credit, *_ in total.said["lines"]:
                if name == "role:receivable":
                    at = total.said["currency"]
                    sums[at] = sums.get(at, 0) + Decimal(debit) - Decimal(credit)
        return sums

    return read


@pytest.fixture
def held(monkeypatch):
    """Put rows before the checks; every listed total is booked unless said."""

    def put(*rows, states=None, documents=None, incomplete=()):
        totals = {}
        for row in rows:
            for total in row.content["totals"]:
                at = (total["currency"], total["number"])
                state, reason = (states or {}).get(at, ("booked", ""))
                held_in = (documents or {}).get(at)
                totals[at] = figures._Total(total, state, reason, uuid4(), held_in)
        sender = figures._Sender(
            list(rows),
            totals,
            {row.number for row in rows},
            "billing",
            rows[-1].number,
            rows[-1].received_at,
            tuple(incomplete),
        )
        monkeypatch.setattr(
            figures, "_senders", stand_in(figures._senders, lambda *a: [sender])
        )
        monkeypatch.setattr(figures, "_receivable_read", _as_sent(totals))

    return put


def _find(code: str) -> tuple:
    (check,) = (c for c in figures.CHECKS if c.code == f"ledger.figure_{code}")
    return check.find(None, uuid4())


_FIRST = _row(1, owed="0", tax="0")


def _second(**said):
    values = {"totals": [_total(1)], "moved": _moved(), "owed": "10", "tax": "1"}
    return _row(2, **{**values, **said})


def _quiet() -> None:
    for code in ("day_differs", "receivable_differs", "tax_differs"):
        assert _find(code) == ()


def test_what_agrees_shows_nothing(held) -> None:
    held(_FIRST, _second())
    _quiet()


def test_the_starting_difference_is_shown_once_and_never_in_a_day(held) -> None:
    held(_row(1, owed="500"), _second(owed="510"))
    _quiet()
    (start,) = _find("start_difference")
    assert start.amount == Decimal(500)


def test_a_document_without_a_kept_booking_is_a_finding(held) -> None:
    second = _second(owed="30", without_order=[["NGN", 1, "20"]])
    held(_FIRST, second)
    assert [r.amount for r in _find("receivable_differs")] == [Decimal(20)]
    assert [r.amount for r in _find("document_without_order")] == [Decimal(20)]


def test_a_total_that_waits_is_shown_with_its_reason_and_is_no_difference(held) -> None:
    held(_FIRST, _second(), states={("NGN", 1): ("waiting", "month closed")})
    _quiet()
    (waits,) = _find("total_waiting")
    assert "month closed" in waits.record


def test_what_is_explained_later_leaves_the_list(held) -> None:
    held(_FIRST, _second(), states={("NGN", 1): ("not_counted", "taken back")})
    assert _find("day_differs")
    held(_FIRST, _second())
    _quiet()


def test_a_total_taken_back_counts_as_not_booked(held) -> None:
    held(_FIRST, _second(), states={("NGN", 1): ("not_counted", "was taken back")})
    (balance,) = _find("receivable_differs")
    assert balance.amount == Decimal(10)
    assert "was taken back" in balance.record
    assert any("was taken back" in r.record for r in _find("day_differs"))


def test_a_wrong_tax_shows_where_the_receivable_agrees(held) -> None:
    held(_FIRST, _second(tax="2"))
    assert _find("receivable_differs") == ()
    (tax,) = _find("tax_differs")
    assert tax.amount == Decimal(1) and "not explained" in tax.record


def test_each_currency_by_itself_and_never_netted(held) -> None:
    second = _second(
        totals=[_total(1), _total(1, currency="USD")],
        moved=[*_moved("11"), *_moved("9", "USD")],
    )
    second.content["owed"] = [["NGN", "11", "0", "0"], ["USD", "9", "0", "0"]]
    held(_FIRST, second)
    found = {r.record.split()[1]: r.amount for r in _find("receivable_differs")}
    assert found == {"NGN": Decimal(1), "USD": Decimal(-1)}


def test_keys_that_differ_are_two_lines(held) -> None:
    held(_FIRST, _second(moved=_moved(keys=[["revenue_class", "y"]])))
    assert len(_find("day_differs")) == 2


def test_the_smallest_difference_is_shown(held) -> None:
    held(_FIRST, _second(moved=_moved("10.000001"), owed="10.000001"))
    assert _find("day_differs")[0].amount == Decimal("0.000001")
    assert _find("receivable_differs")[0].amount == Decimal("0.000001")


def test_the_change_adds_up_over_the_rows(held) -> None:
    held(_FIRST, _second(), _row(3, owed="10", tax="1"))
    _quiet()


def test_a_journal_by_hand_is_shown_as_another_entry(held, monkeypatch) -> None:
    held(_FIRST, _second())
    monkeypatch.setattr(figures, "resolve_strict", lambda *a, **k: {"receivable": "a"})
    monkeypatch.setattr(figures, "rules_spec", lambda owner: None)
    asked: list = []

    def execute(sql, values):
        asked.append(values)
        return [SimpleNamespace(currency="NGN", amount=Decimal(7))]

    (other,) = figures._other_entries(SimpleNamespace(execute=execute), uuid4())
    assert other.amount == Decimal(7)
    assert asked[0]["accounts"] == ["a"] and len(asked[0]["journals"]) == 1


def test_a_row_left_out_or_long_in_coming_is_a_finding(held, monkeypatch) -> None:
    monkeypatch.setattr(figures, "resolve_strict", lambda *a, **k: 30)
    late = _row(3)
    late.received_at = datetime.now(UTC) - timedelta(hours=31)
    held(_FIRST, late)
    said = [r.record for r in _find("row_missing")]
    assert any("#2 is missing" in r for r in said)
    assert any("since #3" in r for r in said)


def _books(entry=None, refused=(), receipts=(), nothing=()):
    """The four reads of `_states`, in the order it makes them."""
    held = [] if entry is None else [entry]
    found = iter((list(receipts), held, list(refused), list(nothing)))
    return SimpleNamespace(scalars=lambda statement: next(found))


@pytest.fixture
def no_words(monkeypatch) -> None:
    """The sending application has said no words for its tax codes."""
    monkeypatch.setattr(figures, "words", stand_in(figures.words, lambda *a: {}))


def _state(refused=None, *, received=False, late=False, noted=False, **entry):
    tenant_id, said = uuid4(), entry.pop("said", None) or _total(1)
    total, content = figures._identity(None, tenant_id, "s", said, {})
    at = {"owner": total.owner, "document_kind": total.document_kind}
    row = None
    if entry:
        row = SimpleNamespace(
            id=uuid4(),
            number="JV-1",
            source_owner=total.owner,
            source_document_kind=total.document_kind,
            source_document_id=str(total.document_id),
            status=entry.get("status", JournalStatus.POSTED),
            source_fingerprint=entry.get("content", content),
        )
    kept = []
    if refused:
        kept = [
            SimpleNamespace(**at, document_id=str(total.document_id), reason=refused)
        ]
    receipts = []
    if received:
        receipts = [
            SimpleNamespace(
                currency="NGN", number=1, documents=3, total_id=None, tax_words=None
            )
        ]
    nothing = []
    if noted:
        nothing = [SimpleNamespace(**at, document_id=str(total.document_id))]
    db = _books(row, kept, receipts, nothing)
    (state,) = figures._states(db, tenant_id, "s", [(said, late)]).values()
    return state


@pytest.mark.usefixtures("no_words")
def test_how_a_total_stands_is_read_from_the_books() -> None:
    assert _state(status=JournalStatus.POSTED).state == "booked"
    assert _state(status=JournalStatus.REVERSED).state == "not_counted"
    assert _state(content="other").state == "not_counted"
    assert _state(refused="month closed").reason == "month closed"
    assert _state().state == "waiting"


_TAX_ONLY = {
    **_total(1),
    "lines": [
        ["role:output_tax_unsettled", "1", "0", [], [["tax_code_id", "vat"]]],
        ["role:output_tax_settled", "0", "1", [], [["tax_code_id", "vat"]]],
    ],
}


@pytest.mark.usefixtures("no_words")
def test_a_tax_total_that_never_came_is_not_taken_as_booked() -> None:
    # the rules would book nothing of it: only its arrival, noted, may count
    assert _state(said=_TAX_ONLY).state == "waiting"
    late = _state(said=_TAX_ONLY, late=True)
    assert (late.state, late.reason) == ("not_counted", "not received")
    came = _state(said=_TAX_ONLY, late=True, received=True, noted=True)
    assert (came.state, came.documents) == ("booked", 3)


@pytest.mark.usefixtures("no_words")
def test_a_total_received_and_not_booked_is_reported_when_late() -> None:
    assert _state(received=True).state == "waiting"
    late = _state(received=True, late=True)
    assert (late.state, late.reason) == ("not_counted", "received and not booked")


def _booking_nothing(monkeypatch, lines, held=None):
    said: list = []
    added: list = []
    ledger = SimpleNamespace(book=lambda db, **kw: said.append(kw["kind"]))
    monkeypatch.setattr(commands, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(
        commands, "with_accounts", stand_in(commands.with_accounts, lambda *a: lines)
    )
    monkeypatch.setattr(commands, "run_command", lambda *a: "ran")
    db = SimpleNamespace(scalar=lambda q: held, add=added.append, flush=lambda: None)
    total, _ = figures._identity(None, uuid4(), "s", _TAX_ONLY, {})
    ctx = SimpleNamespace(db=db, tenant_id=total.tenant_id, actor_id="job")
    answer = commands.book_daily_total(ctx, total, key=None)
    return answer, said, added


def test_a_total_the_rules_book_as_nothing_is_noted_and_no_error(monkeypatch) -> None:
    answer, said, added = _booking_nothing(monkeypatch, ())
    assert answer is None and said == ["daily_total"]
    assert [(row.number, row.currency_code) for row in added] == [(1, "NGN")]
    _, _, again = _booking_nothing(monkeypatch, (), held=uuid4())
    assert again == []
    answer, _, added = _booking_nothing(monkeypatch, ("a line",))
    assert answer == "ran" and added == []


def test_a_total_no_longer_waited_for_is_a_finding(held, monkeypatch) -> None:
    refused: dict = {}
    monkeypatch.setattr(
        figures, "refused_here", stand_in(figures.refused_here, lambda *a: refused)
    )
    held(_FIRST, _second(), states={("NGN", 1): ("not_counted", "not received")})
    (found,) = _find("total_not_booked")
    assert "not received" in found.record and _find("total_waiting") == ()
    # the same line, once the connection holds a refused delivery of it (D-2492)
    refused["", "total billing NGN #1"] = "its two sides differ"
    (why,) = _find("total_not_booked")
    assert why.record == "total billing NGN #1: refused: its two sides differ"
    assert why.key == found.key == found.record, "one finding, told once"


def test_another_number_of_documents_shows_though_amounts_agree(held) -> None:
    second = _second(documents=[["billing", "NGN", 2]])
    held(_FIRST, second, documents={("NGN", 1): 1})
    _quiet()
    (found,) = _find("documents_differ")
    assert "sender 2, in its totals 1" in found.record
    held(_FIRST, second, documents={("NGN", 1): 2})
    assert _find("documents_differ") == ()


def test_a_received_total_is_noted_once() -> None:
    added: list = []
    record = SimpleNamespace(
        payload={"record": {**_total(1), "members": [["billing", "x", "1", "book"]]}},
        tenant_id=uuid4(),
        installation_id=uuid4(),
    )
    db = SimpleNamespace(scalar=lambda q: None, add=added.append, flush=lambda: None)
    figures.note_total(db, record)
    db.scalar = lambda q: added[0]
    figures.note_total(db, record)
    assert [(row.number, row.documents) for row in added] == [(1, 1)]


def _piece(number: int, index: int, of: int, *totals):
    row = _row(number, totals=totals)
    row.content["piece"] = [index, of]
    return row


def test_a_row_in_pieces_counts_only_when_every_piece_is_here() -> None:
    first, second = _piece(1, 1, 2, _total(1)), _piece(2, 2, 2, _total(2))
    rows, incomplete = figures._whole([first])
    assert rows == [] and incomplete[0][:3] == (1, 1, 2)
    rows, incomplete = figures._whole([first, second])
    assert incomplete == []
    assert [t["number"] for t in rows[0].content["totals"]] == [1, 2]
    rows, incomplete = figures._whole([second])
    assert rows == [] and incomplete[0][:3] == (1, 1, 2)


def test_a_row_with_a_piece_missing_is_a_finding(held, monkeypatch) -> None:
    monkeypatch.setattr(figures, "resolve_strict", lambda *a, **k: 30)
    old = datetime.now(UTC) - timedelta(hours=31)
    held(_FIRST, incomplete=[(2, 1, 3, old)])
    assert any("1 of 3 pieces" in r.record for r in _find("row_missing"))


def test_a_finding_no_longer_found_is_kept_as_it_was_last_said() -> None:
    def line(code: str, record: str) -> SimpleNamespace:
        said = ("tenant_id", "check_code", "owner", "record_id", "what", "solve")
        values = dict.fromkeys(said, "x")
        values.update(check_code=code, record_id=record)
        return SimpleNamespace(**values, solver_right="r", since=None, amount=None)

    kept: list = []
    db = SimpleNamespace(add_all=kept.extend)
    check = SimpleNamespace(code="ledger.figure_day_differs")
    before = [line(check.code, "a: billing 1"), line(check.code, "b: billing 2")]
    found = [MoneyRow("a: billing 3", None, None)]
    exceptions._keep_solved(db, check, before, found, date(2026, 6, 3))
    assert [(row.record_id, row.solved_on) for row in kept] == [
        ("b: billing 2", date(2026, 6, 3))
    ]


def test_the_solved_list_shows_only_what_the_person_may_see() -> None:
    ctx = SimpleNamespace(tenant_id=uuid4(), permissions=frozenset({"a.b.c"}))
    asked = solved_findings.LIST.reader._mine(ctx, MoneyFindingSolved)
    assert "solver_right IN" in str(asked)


def test_a_row_never_changes() -> None:
    body = {"number": 1, "day": "2026-06-01"}
    checksum = figures.fingerprint_of(body)
    added: list = []
    record = SimpleNamespace(
        payload={"id": "x", "record": {**body, "checksum": checksum}},
        tenant_id=uuid4(),
        installation_id=uuid4(),
    )
    db = SimpleNamespace(scalar=lambda q: None, add=added.append, flush=lambda: None)
    figures.receive(db, record)
    assert added[0].content == body
    db.scalar = lambda q: checksum
    figures.receive(db, record)
    assert len(added) == 1
    db.scalar = lambda q: "other"
    with pytest.raises(ValueError):
        figures.receive(db, record)
    record.payload["record"]["day"] = "2026-06-02"
    with pytest.raises(ValueError):
        figures.receive(db, record)


def test_the_flow_is_declared_and_every_check_says_what_it_does_not_prove() -> None:
    from dotmac_accounting.totals_flow import module_with_totals

    assert any(
        c.entry is figures.CONTROL_FIGURES for c in module_with_totals.contributions
    )
    assert all("Not proven" in check.solve for check in figures.CHECKS)


def test_a_refused_total_is_a_finding_after_the_late_hours() -> None:
    assert _state(refused="month closed").state == "waiting"
    late = _state(refused="month closed", late=True)
    assert (late.state, late.reason) == ("not_counted", "month closed")


def test_a_total_naming_another_apps_account_stops_no_other_check() -> None:
    foreign = {**_total(2), "lines": [["account-7", "1", "0", [], []]]}
    db = _books(None, (), (), ())
    listed = [(foreign, False), (_total(1), False)]
    found = figures._states(db, uuid4(), "s", listed)
    bad = found[("NGN", 2)]
    assert (bad.state, bad.reason) == ("not_counted", "names another app's account")
    assert found[("NGN", 1)].state == "waiting"


def test_the_receivable_is_what_the_accounts_say(held, monkeypatch) -> None:
    held(_FIRST, _second())
    monkeypatch.setattr(
        figures,
        "_receivable_read",
        stand_in(figures._receivable_read, lambda *a: {"NGN": Decimal(4)}),
    )
    (found,) = _find("receivable_differs")
    assert found.amount == Decimal(6) and "books 4" in found.record


def test_what_is_held_back_is_shown_with_its_oldest_day(held) -> None:
    second = _second(held=[["NGN", "2026-05-30"]])
    second.content["owed"] = [["NGN", "10", "3", "0"]]
    held(_FIRST, second)
    (row,) = _find("held_back")
    assert row.amount == Decimal(3) and "oldest day 2026-05-30" in row.record


def test_a_total_of_a_run_without_a_row_is_listed_not_compared(held) -> None:
    second = _second(totals=[_total(1), _total(2)], unmoved=[["NGN", 1]])
    held(_FIRST, second)
    assert _find("day_differs") == ()
    (row,) = _find("not_compared")
    assert "NGN #1" in row.record


def test_what_is_not_proven_is_said() -> None:
    for said in ("opposite mistakes", "exchange rate"):
        assert all(said in check.solve for check in figures.CHECKS)


@pytest.mark.usefixtures("no_words")
def test_a_total_a_person_left_out_is_not_counted_and_says_why() -> None:
    tenant_id, said = uuid4(), _total(1)
    receipt = SimpleNamespace(
        currency="NGN",
        number=1,
        documents=1,
        total_id=None,
        tax_words=None,
        counts=False,
        counts_why="typed twice",
    )
    db = _books(receipts=[receipt])
    (found,) = figures._states(db, tenant_id, "s", [(said, False)]).values()
    assert found.state == "not_counted"
    assert found.reason == "left out by a person: typed twice"
    row = SimpleNamespace(content={"owner": "billing", "receivable_role": "receivable"})
    assert figures._books_receivable(None, tenant_id, row, [found], "booked") == {}
