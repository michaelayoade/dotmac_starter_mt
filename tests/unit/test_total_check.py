"""What Accounting takes of another application's daily total (D-2276, D-2277): one
question, on every road, before any account is looked up. Written new, not run."""

# ruff: noqa: F811 - the imported fixtures are the arguments
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import create_autospec

import dotmac_durable_timers
import pytest
from dotmac_accounting import (
    book_again,
    control_figures,
    notices,
    posting_jobs,
    roles,
    total_check,
    total_vat,
    totals_flow,
    totals_restore,
)
from dotmac_accounting.commands import DailyTotal
from dotmac_accounting.models import ReceivedTotal
from dotmac_accounting.money_checks import KEPT_WHOLE
from dotmac_accounting.refused_entry import kept_form
from dotmac_accounting.totals_flow import TotalArgs, book_total, entry_of_total
from dotmac_integration.flows import RecordRefused
from dotmac_kernel import role_rights
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_posting_contracts import (
    DAILY_TOTAL_WORDS,
    DailyTotalMessage,
    UnreadableTotal,
    daily_total,
    read_daily_total,
)
from sqlalchemy.orm import Session

from tests.unit.test_accounting_daily_total import (  # noqa: F401
    _company,
    as_a_command,
    db,
)

TENANT = uuid.uuid4()
KEY = Key("form", "x")
_ISSUED = ["document_issued_on", "2026-08-19"]
_CLASS = ["revenue_class", "services"]


def _said(**more) -> dict:
    return {
        "number": 3,
        "owner": "billing",
        "day": "2026-08-19",
        "currency": "NGN",
        "rate": None,
        "members": [["billing", "posting", "a", "book"]],
        "checksum": "c",
        "lines": [
            ["role:receivable", "107.50", "0", [], []],
            ["role:revenue", "0", "100.00", [], [_CLASS]],
            [
                "role:output_tax_settled",
                "0",
                "7.50",
                [],
                [["tax_code_id", "std"], _ISSUED],
            ],
        ],
        **more,
    }


def _with(line: list) -> dict:
    return _said(lines=[["role:receivable", "10", "0", [], []], line])


@pytest.fixture
def no_ids(monkeypatch) -> list:
    """No value is the id of an account here. What was asked, in order."""
    asked: list = []

    def never(*a):
        asked.append(a[2:])
        return False

    monkeypatch.setattr(
        "dotmac_accounting.total_check.only_by_its_id",
        stand_in(roles.only_by_its_id, never),
    )
    return asked


def _asked(said: dict, db=None, tenant=TENANT):
    return total_check.not_taken(db, tenant, read_daily_total(said))


def _why(said: dict) -> str:
    kept = _asked(said)
    return "" if kept is None else kept.why


_INVOICE = ("billing", "posting", str(TENANT))


def test_the_message_is_a_typed_value_or_no_total_at_all() -> None:
    said = read_daily_total(_said(settles=[[0, "billing", "posting", str(TENANT)]]))
    owed, sold, _ = said.lines
    assert (said.number, said.day, owed.role) == (3, date(2026, 8, 19), "receivable")
    assert (owed.debit, sold.keys) == (Decimal("107.50"), (tuple(_CLASS),))
    assert owed.pays_off is not None
    assert owed.pays_off.id == TENANT and sold.pays_off is None
    assert set(DailyTotalMessage.__annotations__) == set(DAILY_TOTAL_WORDS)
    line = ["role:receivable", "x", "0", [], []]
    for wrong in (
        None,
        [],
        {},
        _said(lines="none"),
        _said(lines=[line]),
        _said(lines=[line[:4]]),
        _said(lines=[["role:cash", "1", "0", [], [["source"]]]]),
        _said(number=None),
        _said(number="x"),
        _said(day="tomorrow"),
        _said(settles=[[0, "billing", "posting", "no id"]]),
        # D-2479: which line is paid off, or whether it may wait, can't be told
        _said(settles=[[0, *_INVOICE], [0, *_INVOICE]]),
        _said(settles=[[3, *_INVOICE]]),
        _said(settles=[[-1, *_INVOICE]]),
        _said(settles=[["0", *_INVOICE]]),
        _said(settles=[[False, *_INVOICE]]),
        _said(may_post_later="false"),
        _said(may_post_later=None),
        _said(rate=[]),
        # an amount is text or a whole number: never a yes, a float or "nan"
        _said(lines=[["role:cash", True, "0", [], []]]),
        _said(lines=[["role:cash", 10.5, "0", [], []]]),
        _said(lines=[["role:cash", "NaN", "0", [], []]]),
        _said(rate=True),
    ):
        with pytest.raises(UnreadableTotal):
            read_daily_total(wrong)


_FIGURE = [
    "NGN",
    "2026-08-19",
    "std",
    "standard_rated",
    "0.075",
    "output",
    False,
    "100.00",
    "7.50",
    "0",
]


def _figure(at: int, value: object) -> list:
    return [*_FIGURE[:at], value, *_FIGURE[at + 1 :]]


@pytest.mark.parametrize(
    "wrong",
    [
        {"tax": "none"},
        {"tax": [_FIGURE[:9]]},
        {"tax": [[*_FIGURE, "0"]]},
        {"tax": [_figure(1, "tomorrow")]},
        {"tax": [_figure(6, "false")]},  # a word is a yes to Python
        {"tax": [_figure(6, 0)]},
        {"tax": [_FIGURE, _figure(7, "x")]},
        {"tax": [_figure(8, 7.5)]},
        {"tax": [_figure(9, False)]},
        {"tax": [_figure(8, None)]},
        {"takes_back": "12"},  # totals 1 and 2, letter by letter
        {"takes_back": 12},
        {"takes_back": ["12"]},
        {"takes_back": [True]},
        {"takes_back": [12.0]},
        {"members": [["billing", "posting", "a", "back"]]},
        {"members": "one"},
    ],
    ids=repr,
)
def test_the_vat_and_what_is_taken_back_read_one_way_or_not_at_all(wrong) -> None:
    """D-2427. A total without lines is asked the same: it carries VAT only."""
    for said in (_said(**wrong), _said(**wrong, lines=[])):
        with pytest.raises(UnreadableTotal):
            read_daily_total(said)


def test_a_total_that_cannot_be_read_is_refused_in_words_without_its_content() -> None:
    """D-2492: they are shown on the connection's page, which more people read."""
    secret = "Made-up Customer"
    for wrong in (
        {"day": secret},
        {"number": secret},
        {"settles": [[0, "billing", "posting", secret]]},
        {"settles": [[secret, *_INVOICE]]},
        {"rate": secret},
        {"tax": [_figure(6, secret)]},
        {"lines": [["role:cash", "5", "0", [], []]]},  # one side only
    ):
        record = SimpleNamespace(
            tenant_id=TENANT,
            installation_id="c",
            payload={"id": "a", "record": _said(**wrong)},
        )
        with pytest.raises(RecordRefused, match="it can't be read: ") as refused:
            totals_flow.DAILY_TOTALS.apply(None, record)
        assert secret not in refused.value.words


def test_a_refused_record_is_called_by_its_name_and_number_only() -> None:
    called = totals_flow.DAILY_TOTALS.names
    figure = control_figures.CONTROL_FIGURES.names
    assert called is not None and figure is not None
    good = {"owner": "billing", "currency": "NGN", "number": 7, "lines": "none"}
    assert called({"record": good}) == "total billing NGN #7"
    assert called({"record": {**good, "number": "7"}}) == "total billing NGN #7"
    for wrong in (
        {},
        {"record": None},
        {"record": {**good, "owner": "Made-up Customer, 1 Road"}},
        {"record": {**good, "currency": ["NGN"]}},
        {"record": {**good, "number": True}},
        {"record": {**good, "number": "seven"}},
    ):
        assert called(wrong) == ""
    assert figure({"record": {"number": 3}}) == "control figure #3"
    assert figure({"record": {"number": "x"}}) == figure({}) == ""


def test_what_billing_says_of_vat_and_documents_is_read() -> None:
    said = _said(
        tax=[_FIGURE, _figure(6, True), _figure(4, "")],
        takes_back=[1, 2],
        members=[
            ["billing", "posting", "a", "book"],
            ["billing", "posting", "b", "end"],
        ],
    )
    assert read_daily_total(said).number == 3
    assert read_daily_total(_said(members=["one", "two"])).number == 3


def test_a_key_without_a_word_is_not_taken(no_ids) -> None:
    assert "exactly one of" in _why(
        _with(["role:cash", "0", "10", [], [["source", 7]]])
    )


def test_what_the_contract_has_is_taken(no_ids) -> None:
    assert _why(_said()) == ""
    assert _why(_with(["role:cash", "0", "10", [], [["destination", "GTB"]]])) == ""
    assert no_ids == [("billing", "cash", "GTB")]
    assert _why(_with(["role:cash", "0", "10", [], [["source", "x"]]])) == ""


@pytest.mark.parametrize(
    ("line", "word"),
    [
        # an account of these books by its code or id
        (["role:account_code", "0", "10", [], [["code", "1200"]]], "names roles"),
        (["1200", "0", "10", [], []], "names roles"),
        (["role:revenue", "0", "10", [["d", "v"]], [_CLASS]], "names roles"),
        (["role:deposit", "0", "10", [], []], "the role deposit of billing"),
        # exactly one key that chooses the account
        (["role:revenue", "0", "10", [], []], "revenue line says nothing"),
        (
            ["role:cash", "0", "10", [], [["destination", "a"], ["source", "b"]]],
            "exactly one of",
        ),
        (["role:cash", "0", "10", [], [["source", "a"], ["source", "b"]]], "exactly"),
        (["role:revenue", "0", "10", [], [["tax_code_id", "std"]]], "revenue_class"),
        (["role:receivable", "0", "10", [], [["source", "b"]]], "no key"),
        # the keys that must be there
        (
            ["role:output_tax_settled", "0", "10", [], [["tax_code_id", "std"]]],
            "document_issued_on",
        ),
    ],
)
def test_what_it_lacks_is_named_and_not_taken(no_ids, line, word) -> None:
    assert word in _why(_with(line))
    assert no_ids == []  # refused before any account is looked at


def test_only_an_unknown_role_is_a_matter_of_updating(no_ids) -> None:
    kept = _asked(_with(["role:deposit", "0", "10", [], []]))
    assert kept.unknown == "the role deposit" and "Update" in kept.why
    kept = _asked(_with(["1200", "0", "10", [], []]))
    assert kept.unknown == ""


def test_only_an_owner_of_the_contract_is_taken(no_ids, flow) -> None:
    """D-2277: a total of Sub that says "payroll" is not booked by payroll's rules,
    which these books have where Payroll is installed."""
    kept = _asked(_said(owner="payroll"))
    assert kept.unknown == "what payroll books" and "payroll" in kept.why
    pays = [[0, "payroll", "run", str(uuid.uuid4())]]
    assert "payroll" in _why(_said(settles=pays))
    assert _why(_said(settles=[[0, "billing", "posting", str(uuid.uuid4())]])) == ""
    flow.look(_said(owner="payroll"))
    assert flow.booked == [] and "payroll" in flow.kept[0]["reason"]
    assert no_ids == []


def test_an_unknown_word_keeps_the_whole_total(no_ids, flow, again) -> None:
    """Whether it changes the booking can't be told. The word comes first: the lines
    may mean something else with it."""
    said = _said(gross=True)
    kept = _asked(said)
    assert kept.unknown == "the word 'gross'" and "'gross'" in kept.why
    assert "'gross'" in _why({**said, "owner": "payroll"})
    flow.look(said)
    assert flow.booked == [] and "'gross'" in flow.kept[0]["reason"]
    # the kept entry does not have the word, the message does
    again.messages = [read_daily_total(said)]
    why = book_again._plan(again.ctx, _line(said), KEY, by_job=False)
    assert isinstance(why, str) and "'gross'" in why
    every = {word: None for word in DAILY_TOTAL_WORDS}
    assert total_check.unknown_word(every) is None


def test_the_vat_of_a_total_with_an_unknown_word_waits_too(monkeypatch) -> None:
    """Neither half of it is taken; after the update the job puts it in."""
    taken: list = []

    def bring(*a):
        taken.append(a[2])
        return True, ""

    monkeypatch.setattr(total_vat, "bring", bring)
    row = ReceivedTotal(
        vat_placed=False,
        held="",
        figures=[["NGN"]],
        counts=None,
        vat_note="",
        message=_said(gross=True),
    )
    db = create_autospec(Session, instance=True)
    total_vat.place(db, TENANT, row, datetime.now(UTC))
    assert taken == [] and row.vat_placed is False
    assert "VAT not in the register" in row.vat_note and "'gross'" in row.vat_note
    known = {**DAILY_TOTAL_WORDS, "gross": True}
    monkeypatch.setattr(daily_total, "DAILY_TOTAL_WORDS", known)
    total_vat.place(db, TENANT, row, datetime.now(UTC))
    assert taken == [row] and row.vat_placed and row.vat_note == ""
    # the word is known now, and the rest still can't be read: neither half
    row.vat_placed, row.message = False, _said(gross=True, may_post_later="no")
    total_vat.place(db, TENANT, row, datetime.now(UTC))
    assert taken == [row] and row.vat_placed is False
    assert "it can't be read" in row.vat_note
    assert {name for name, _, _ in db.method_calls} <= {"flush"}


def test_a_word_that_turns_out_to_be_no_content_changes_no_total(monkeypatch) -> None:
    """Told again after the update, the kept one is still the same total."""
    said = _said(note="x")
    held = ReceivedTotal(
        fingerprint=control_figures.total_fingerprint(said),
        amounts_fingerprint=None,
        day=date(2026, 8, 19),
        documents=1,
        figures=None,
        message=said,
    )
    db = create_autospec(Session, instance=True)
    db.scalar.return_value = held
    record = SimpleNamespace(
        tenant_id=TENANT, installation_id="c", payload={"id": "a", "record": said}
    )
    monkeypatch.setattr(
        control_figures, "NOT_CONTENT", ("checksum", "may_post_later", "note")
    )
    assert control_figures.note_total(db, record) is held
    other = {**record.payload, "record": {**said, "currency": "NGN", "rate": "2"}}
    record.payload = other
    with pytest.raises(ValueError, match="another total"):
        control_figures.note_total(db, record)
    assert {name for name, _, _ in db.method_calls} == {"scalar"}


def test_only_what_an_update_may_know_is_told(monkeypatch) -> None:
    """To who can update this application and to who books, once for each total."""
    raised, rights = [], []
    keeper, books = uuid.uuid4(), uuid.uuid4()
    held = {role_rights.GIVE_ROLES: {keeper}, notices.BOOKS: {books, keeper}}

    def active_with(db, tenant, code):
        rights.append(code)
        return set(held[code])

    monkeypatch.setattr(
        "dotmac_kernel.role_rights.active_with",
        stand_in(role_rights.active_with, active_with),
    )
    monkeypatch.setattr(
        "dotmac_accounting.notices.raise_notice",
        stand_in(raise_notice, lambda *a, **k: raised.append((a[2], k))),
    )
    received = SimpleNamespace(
        id=uuid.uuid4(),
        total_id="t-3",
        application="sub",
        number=3,
        currency="NGN",
        day=date(2026, 8, 19),
        counts=None,
        entry_n=None,
        held="",
        booked_number=None,
    )
    queued: list = []
    noted: list = []

    def note_total(*a):
        noted.append(a)
        return received

    monkeypatch.setattr(totals_flow, "note_total", note_total)
    monkeypatch.setattr(totals_flow, "_keep_words", lambda *a: None)
    monkeypatch.setattr(totals_flow, "place", lambda *a: None)
    monkeypatch.setattr(
        dotmac_durable_timers, "enqueue_task", lambda db, **k: queued.append(k)
    )

    def arrives(said: dict) -> None:
        payload = {"id": "t-3", "record": said, "source_application": "sub"}
        db = create_autospec(Session, instance=True)
        totals_flow.queue_total(
            db,
            SimpleNamespace(tenant_id=TENANT, installation_id="c", payload=payload),
        )
        assert db.method_calls == []

    arrives(_said())
    arrives(_with(_BY_CODE))  # the sender is wrong: no update helps
    assert raised == []
    for said, what in (
        (_with(["role:deposit", "0", "10", [], []]), "the role deposit"),
        (_said(gross=True), "the word 'gross'"),
        (_said(gross=True, lines=[]), "the word 'gross'"),  # VAT only
        (_said(owner="payroll"), "what payroll books"),
    ):
        arrives(said)
        code, asked = raised.pop()
        assert code == notices.TOTAL_UNKNOWN and asked["values"]["what"] == what
        assert asked["values"]["sender"] == "sub"
        assert set(asked["audiences"]["staff"]) == {keeper, books}
        assert asked["key"] == "accounting.total_unknown:t-3"
    for wrong in (  # a known word: refused before anything is kept
        _said(may_post_later="false"),
        _said(lines=_said()["lines"][:2]),  # the two sides differ
        _said(lines=[], tax=[_FIGURE[:9]]),
    ):
        kept = len(noted)
        with pytest.raises(ValueError):
            arrives(wrong)
        assert len(noted) == kept
    # with an unknown word it may mean something else: kept whole
    arrives(_said(gross=True, may_post_later="false"))
    assert raised.pop()[1]["values"]["what"] == "the word 'gross'"
    received.held = "waits for a person"  # after a restore: told all the same
    arrives(_said(gross=True))
    assert len(raised) == 1 and len(queued) == 7
    declared = {one.code: one for one in notices.NOTICES}[notices.TOTAL_UNKNOWN]
    assert set(declared.channels) == {"screen", "email"}
    texts = [one for one in notices.TEXTS if one.code == notices.TOTAL_UNKNOWN]
    assert len(texts) == 2


def test_an_account_named_by_its_id_needs_a_rule(db, monkeypatch) -> None:
    """D-2276: an own id answers a document made here, never one of another
    application; the rule by that name does."""
    scope, cash, _, _, rules = _company(db, monkeypatch)
    own = str(cash.id)
    ask = (db, scope.tenant_id, "billing", "cash")
    assert roles.only_by_its_id(*ask, own)
    assert roles.only_by_its_id(*ask, own.upper())
    assert not roles.only_by_its_id(*ask, "GTB")
    assert not roles.only_by_its_id(*ask, str(uuid.uuid4()))  # no account here
    assert roles._named_bank(db, scope.tenant_id, rules, "cash", own) == own
    said = _with(["role:cash", "0", "10", [], [["destination", own]]])
    kept = _asked(said, db, scope.tenant_id)
    assert "names a ledger account by its id" in kept.why and own in kept.why
    rules["cash"] = {"destination": {own: own}}
    assert _asked(said, db, scope.tenant_id) is None


def test_every_line_that_names_no_role_can_be_kept() -> None:
    """The whole total is kept, whatever a line says."""
    for line in (
        ["1200", "0", "10", [], []],
        ["role:no name", "0", "10", [], []],
        ["role:cash", "0", "10", [], [["source", "a"], ["source", "b"]]],
    ):
        said = _with(line)
        with pytest.raises(totals_flow.NotRoles, match="names roles"):
            entry_of_total(said)
        entry = entry_of_total(said, as_sent=True)
        assert [x.role for x in entry.lines] == ["receivable", "not_taken"]
        assert sum(x.debit - x.credit for x in entry.lines) == Decimal(0)


# -- the roads ----------------------------------------------------------------


@pytest.fixture
def flow(monkeypatch, no_ids):
    """The task that books a total, over stand-ins for the database."""
    held = SimpleNamespace(kept=[], booked=[], standing=None, open=False)
    ledger = SimpleNamespace(
        booked=lambda db, **k: held.standing,
        not_booked=lambda db, **k: held.kept.append(k),
    )
    for name, instead in {
        "bound_ledger": lambda: ledger,
        "own_ledger": lambda: ledger,
        "_mapped": lambda *a: {},
        "_kept_whole": lambda *a: held.open,
        "_waits": lambda *a: False,
        "_listed_where_never_sold": lambda *a: False,
        "book_daily_total": lambda ctx, total, key: held.booked.append(total),
    }.items():
        monkeypatch.setattr(totals_flow, name, instead)
    monkeypatch.setattr(totals_restore, "set_aside", lambda *a: None)

    def look(said: dict) -> None:
        db = create_autospec(Session, instance=True)
        with job_run("accounting:book_daily_total"):
            book_total(
                db,
                TotalArgs(content=said, source="s"),
                SimpleNamespace(tenant_id=TENANT),
            )
        assert db.method_calls == []

    held.look = look
    return held


_BY_CODE = ["role:account_code", "0", "10", [], [["code", "1200"]]]


def test_the_booking_keeps_the_whole_total(flow) -> None:
    flow.look(_with(_BY_CODE))
    assert flow.booked == []
    (kept,) = flow.kept
    assert kept["reason"].startswith(KEPT_WHOLE) and len(kept["entry"].lines) == 2
    flow.look(_said())
    assert len(flow.booked) == 1 and len(flow.kept) == 1


def test_one_that_stands_already_stays(flow) -> None:
    """Booked before this was asked, and told again: nothing is listed."""
    flow.standing = "J-1"
    flow.look(_with(_BY_CODE))
    assert flow.kept == [] and len(flow.booked) == 1  # which finds it standing


def test_a_kept_one_is_not_booked_by_being_told_again(flow) -> None:
    flow.open = True
    flow.look(_said())
    assert flow.booked == [] and flow.kept == []


def _line(said: dict, reason: str = "No account is set"):
    entry = entry_of_total(said, as_sent=True)
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        owner=said["owner"],
        document_kind="daily_total",
        document_id=str(uuid.uuid4()),
        day=entry.day,
        currency_code=entry.currency,
        reason=reason,
        entry=kept_form(entry, 3),
    )


@pytest.fixture
def again(monkeypatch, no_ids):
    """'Book again' with one receipt; any look at an account or a month fails."""
    held = SimpleNamespace(messages=[], standing=None)

    def looked(*a, **k):
        raise AssertionError("looked further")

    monkeypatch.setattr(book_again, "CLAIMS", [totals_flow])
    monkeypatch.setattr(totals_restore, "messages_of", lambda *a: held.messages)
    monkeypatch.setattr(
        book_again,
        "bound_ledger",
        lambda: SimpleNamespace(booked=lambda db, **k: held.standing),
    )
    monkeypatch.setattr(book_again, "as_now", looked)
    monkeypatch.setattr(book_again, "with_accounts", looked)
    held.ctx = SimpleNamespace(db=None, tenant_id=TENANT, actor_id="job:x", key="k")
    return held


@pytest.mark.parametrize("by_job", [True, False])
def test_book_again_asks_the_message_as_it_came(again, by_job) -> None:
    """The kept entry says less than the message: that one is asked."""
    row = _line(_said())
    again.messages = [read_daily_total(_with(_BY_CODE))]
    why = book_again._plan(again.ctx, row, KEY, by_job=by_job)
    assert isinstance(why, str)
    assert why.startswith(KEPT_WHOLE) and "names roles" in why
    again.messages = [read_daily_total(_said())]
    with pytest.raises(AssertionError, match="looked further"):  # it goes on
        book_again._plan(again.ctx, row, KEY, by_job=by_job)


def test_without_the_message_what_is_kept_is_asked(again) -> None:
    row = _line(_with(["1200", "0", "10", [], []]))
    why = book_again._plan(again.ctx, row, KEY, by_job=False)
    assert isinstance(why, str) and "names roles" in why
    row = _line(_with(["role:deposit", "0", "10", [], []]))
    why = book_again._plan(again.ctx, row, KEY, by_job=False)
    assert isinstance(why, str) and "the role deposit" in why


def test_where_no_totals_are_taken_none_is_booked(again, monkeypatch) -> None:
    monkeypatch.setattr(book_again, "CLAIMS", [])
    said = book_again._plan(again.ctx, _line(_said()), KEY, by_job=False)
    assert said == book_again._NO_TOTALS


def test_the_word_on_the_opening_balance_asks_it_too(again, monkeypatch) -> None:
    row = _line(_said())
    again.messages = [read_daily_total(_with(_BY_CODE))]
    monkeypatch.setattr(book_again, "_open", lambda *a: [row])
    with pytest.raises(ConflictError, match="names roles"):
        book_again.paid_in_opening(
            again.ctx, str(row.id), {"invoice_day": "2026-07-20", "why": "listed"}
        )


def test_a_press_after_a_restore_asks_the_receipt(monkeypatch, no_ids) -> None:
    """Before an account is looked up, and nothing of the group is put right."""
    monkeypatch.setattr(
        "dotmac_accounting.ledger.own_ledger",
        lambda: SimpleNamespace(catalogues=None),
    )
    looked: list = []
    monkeypatch.setattr(totals_flow, "with_accounts", lambda *a: looked.append(a))
    row = ReceivedTotal(
        message=_with(_BY_CODE),
        number=3,
        day=date(2026, 8, 19),
        currency="NGN",
        amount=Decimal(10),
    )
    total = DailyTotal(
        owner="billing",
        entry=entry_of_total(_said()),
        tenant_id=TENANT,
        number=3,
    )
    db = create_autospec(Session, instance=True)
    with pytest.raises(ConflictError, match="nothing of its group.*names roles"):
        totals_flow._taken_here(db, TENANT, row, total)
    assert looked == [] and db.method_calls == []


def test_the_job_leaves_a_kept_total_to_a_person(monkeypatch) -> None:
    kept = _line(_said(), f"{KEPT_WHOLE}this application does not know the role x")
    other = _line(_said())
    tried: list = []
    monkeypatch.setattr(book_again, "restored_turn", lambda *a, **k: True)
    monkeypatch.setattr(book_again, "_held_back", lambda *a: set())
    monkeypatch.setattr(book_again, "_open", lambda *a: [kept, other])
    monkeypatch.setattr(book_again, "_one_by_one", lambda db, tenant, rows, held: rows)

    def every(ctx, rows, key, by_job):
        tried.extend(rows)
        return 0, 1

    monkeypatch.setattr(book_again, "_all", every)
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    with job_run("job:accounting.book_again"):
        db = create_autospec(Session, instance=True)
        book_again.book_again_job(db, SimpleNamespace(tenant_id=TENANT), None)
    assert tried == [other] and db.method_calls == []
