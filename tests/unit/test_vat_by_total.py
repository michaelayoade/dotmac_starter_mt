"""VAT that travels with a daily total (D-606, D-609, D-692). Written with the
change; not yet run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import control_figures as figures
from dotmac_accounting import total_vat
from dotmac_accounting.commands import DailyTotal
from dotmac_accounting.totals_flow import entry_of_total
from dotmac_billing import daily_total, vat_sent
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_tax import sent


def _content(**more):
    return {
        "number": 1,
        "owner": "billing",
        "day": "2026-03-10",
        "currency": "NGN",
        "lines": [
            ["role:receivable", "1075000", "0", [], []],
            ["role:vat_output", "0", "75000", [], [["tax_code_id", "VAT"]]],
            ["role:revenue", "0", "1000000", [], []],
        ],
        "members": [],
        **more,
    }


def test_the_entry_handed_to_the_books_names_the_tax_by_its_word(monkeypatch) -> None:
    ident = str(uuid4())
    monkeypatch.setattr(vat_sent, "words", lambda db, tenant, ids: {ident: "VAT"})
    entry = Entry(
        date(2026, 3, 10),
        "NGN",
        (Line(role="vat_output", keys=(("tax_code_id", ident),), credit=1),),
    )
    named = vat_sent.named_taxes(None, uuid4(), entry)
    assert named.lines[0].keys == (("tax_code_id", "VAT"),)


def test_an_order_kept_under_the_id_is_totalled_under_the_word() -> None:
    lines = [["role:vat_output", "0", "75000", [], [["tax_code_id", "an-id"]]]]
    assert daily_total._worded(lines, {"an-id": "VAT"})[0][4] == [
        ["tax_code_id", "VAT"]
    ]


def test_the_receiver_may_know_a_tax_under_another_word() -> None:
    entry = entry_of_total(_content(), {"VAT": "VAT-NG"})
    assert entry.lines[1].keys == (("tax_code_id", "VAT-NG"),)


def test_two_senders_first_totals_are_two_documents() -> None:
    tenant = uuid4()
    entry = entry_of_total(_content())
    first = DailyTotal("billing", entry, tenant, 1, source="a")
    second = DailyTotal("billing", entry, tenant, 1, source="b")
    before = DailyTotal("billing", entry, tenant, 1)
    assert len({first.document_id, second.document_id, before.document_id}) == 3


def test_figures_are_kept_for_the_register_and_a_total_without_them_is_listed() -> None:
    row = SimpleNamespace()
    figure = ["NGN", "2026-03-10", "VAT", "standard", "0.075", "output", False]
    total_vat.said_vat(row, _content(tax=[[*figure, "1000000", "75000", "0"]]))
    assert row.figures and not row.vat_placed and row.vat_note == ""
    total_vat.said_vat(row, _content())
    assert row.vat_placed and "by hand" in row.vat_note
    total_vat.said_vat(row, _content(tax=[]))
    assert row.vat_placed and row.vat_note == ""


def test_the_codes_of_the_other_app_are_written_as_pairs() -> None:
    assert total_vat._pairs("VAT=VAT-NG, X = Y") == {"VAT": "VAT-NG", "X": "Y"}
    with pytest.raises(ValueError):
        total_vat._pairs("VAT")


@pytest.mark.parametrize(
    ("filed_here", "books", "totals_on", "files"),
    [
        (True, True, True, True),
        (True, False, False, True),
        (True, False, True, False),
        (False, False, True, False),
    ],
)
def test_one_application_files(
    monkeypatch, filed_here, books, totals_on, files
) -> None:
    monkeypatch.setattr(sent, "resolve", lambda *a, **k: filed_here)
    monkeypatch.setattr(sent, "has_books", lambda: books)
    monkeypatch.setattr(
        sent, "_totals_on", stand_in(sent._totals_on, lambda *a: totals_on)
    )
    assert (sent.files_here(None, uuid4()) == "") is files


def test_filing_is_never_off_in_both(monkeypatch) -> None:
    monkeypatch.setattr(sent, "has_books", lambda: False)
    monkeypatch.setattr(sent, "_totals_on", stand_in(sent._totals_on, lambda *a: False))
    with pytest.raises(ValueError, match="somebody must file"):
        sent.check_filed_here(None, uuid4(), False)
    sent.check_filed_here(None, uuid4(), True)


def test_the_senders_total_is_the_same_by_any_connection() -> None:
    added: list = []
    db = SimpleNamespace(scalar=lambda q: None, add=added.append, flush=lambda: None)
    said = _content(members=[["billing", "x", "1", "book"]], tax=[])
    for _connection in range(2):
        figures.note_total(
            db,
            SimpleNamespace(
                payload={"id": "the-senders-own", "record": said},
                tenant_id=uuid4(),
                installation_id=uuid4(),
            ),
        )
    assert [row.total_id for row in added] == ["the-senders-own"] * 2


def test_a_total_that_carries_only_vat_is_not_waited_for() -> None:
    db = SimpleNamespace(scalars=lambda q: [])
    said = _content(lines=[], members=[])
    found = figures._states(db, uuid4(), "connection", [(said, True)])
    assert [total.state for total in found.values()] == ["booked"]


@pytest.mark.parametrize(
    ("books", "first", "last", "files"),
    [
        (False, date(2026, 1, 1), date(2026, 1, 31), True),
        (False, date(2026, 2, 1), date(2026, 2, 28), False),
        (True, date(2026, 1, 1), date(2026, 1, 31), False),
        (True, date(2026, 2, 1), date(2026, 2, 28), True),
        # across the day: neither
        (False, date(2026, 1, 1), date(2026, 3, 31), False),
        (True, date(2026, 1, 1), date(2026, 3, 31), False),
    ],
)
def test_the_hand_over_day_gives_each_period_one_filer(
    monkeypatch, books, first, last, files
) -> None:
    monkeypatch.setattr(sent, "has_books", lambda: books)
    monkeypatch.setattr(
        sent, "_totals_on", stand_in(sent._totals_on, lambda *a: not books)
    )
    monkeypatch.setattr(
        sent,
        "handed_over_on",
        stand_in(sent.handed_over_on, lambda *a: date(2026, 2, 1)),
    )
    monkeypatch.setattr(sent, "resolve", lambda *a, **k: books)
    period = SimpleNamespace(period_start=first, period_end=last)
    assert (sent.files_here(None, uuid4(), period) == "") is files


@pytest.mark.parametrize(
    ("books", "old", "new", "rhythms", "across", "filed", "said"),
    [
        # a quarter January to March does not start on 1 February
        (True, None, "2026-02-01", ["quarter"], False, False, "inside a return"),
        (True, None, "2026-04-01", ["quarter", "month"], True, False, "runs across"),
        # moved past a filed period
        (True, "2026-04-01", "2026-07-01", ["month"], False, True, "change hands"),
        (True, "2026-04-01", "2026-07-01", ["month"], False, False, ""),
        (False, None, "2026-04-01", ["month"], False, True, "change hands"),
    ],
)
def test_the_hand_over_day_leaves_no_period_without_a_filer(
    monkeypatch, books, old, new, rhythms, across, filed, said
) -> None:
    held = None if old is None else date.fromisoformat(old)
    monkeypatch.setattr(
        sent, "handed_over_on", stand_in(sent.handed_over_on, lambda *a: held)
    )
    monkeypatch.setattr(sent, "has_books", lambda: books)
    monkeypatch.setattr(sent, "resolve", lambda *a, **k: True)
    answers = iter(["a period" if across else None, "a period" if filed else None])
    db = SimpleNamespace(
        scalars=lambda q: rhythms, scalar=lambda q: next(answers, None)
    )
    if said:
        with pytest.raises(ValueError, match=said):
            sent.check_handover_day(db, uuid4(), new)
    else:
        sent.check_handover_day(db, uuid4(), new)


# To be written on a database (PostgreSQL), D-896: late VAT sent and filed at
# the same moment is declared once, also where the sender's save read first.
# To be written on a database (PostgreSQL), D-959: a filed March is corrected
# (500 of late VAT) while the evening's daily total is being made: the 500 is
# declared once, because the new version writes March's period row again.
# To be written on a database (PostgreSQL): a register entry is sent once and a
# filed one never; March 75,000 sent and recorded gives a return to pay 55,000
# against 20,000 on bills; April's 15,000 credit counts against April only; the
# same total twice adds nothing and other content under its number is refused;
# an unknown code waits and stops the filing until the code is there.


def test_a_total_that_names_an_account_is_kept_and_never_taken() -> None:
    """D-614: kept as not booked, under a role no catalogue has."""
    content = _content(lines=[["an-account", "1", "0", [], []]])
    with pytest.raises(ValueError, match="names roles"):
        entry_of_total(content)
    kept = entry_of_total(content, as_sent=True)
    assert kept.lines[0].role == "not_taken"


@pytest.mark.parametrize(
    ("said", "refused"),
    [
        ("2026-11-30", False),
        ("2026-10-15", False),
        ("2026-12-01", True),
        ("2026-12-31", True),
        ("", False),
    ],
)
def test_own_vat_is_said_filed_only_up_to_a_period_that_is_over(
    monkeypatch, said, refused
) -> None:
    """D-960: on 5 December with monthly returns the latest day is 30 November."""
    monkeypatch.setattr(sent, "latest_filed_day", lambda db, t: date(2026, 11, 30))
    if refused:
        with pytest.raises(ValueError, match="at the latest 2026-11-30"):
            sent.check_own_filed(None, uuid4(), said)
    else:
        sent.check_own_filed(None, uuid4(), said)


# To be written on a database (PostgreSQL), D-960: own VAT of an invoice typed
# on 5 January and dated 28 December stays listed although the setting says 31
# December; the settings page says how many entries the latest day would take
# off the list before it is saved.


class _Sets:
    """Tax's register without a database: one code "VAT", what is put in, and
    whether a reference and version is there already."""

    def __init__(self, monkeypatch) -> None:
        self.rows: list = []
        self.found = (
            SimpleNamespace(id=uuid4(), code="VAT"),
            SimpleNamespace(id=uuid4(), currency_code="NGN", minor_units=2),
        )
        rule = SimpleNamespace(
            id=uuid4(),
            version=1,
            rate=Decimal("0.075"),
            treatment_code="standard",
            fact_kind="sale",
            recognition_basis_code="invoice",
            calculation_sequence=100,
            calculation_base_code="source_amount",
        )
        monkeypatch.setattr(sent, "_rules", stand_in(sent._rules, lambda *a: [rule]))
        monkeypatch.setattr(
            sent.charged,
            "_seal",
            stand_in(sent.charged._seal, lambda db, row: self.rows.append(row)),
        )

    def execute(self, query):
        return SimpleNamespace(all=lambda: [self.found])

    def scalar(self, query):
        asked = set(query.compile().params.values()) - {None}
        return next(
            (r.id for r in self.rows if {r.source_ref, r.source_version} <= asked),
            None,
        )

    def said(self) -> list[tuple]:
        return [
            (str(r.source_amount), str(r.tax_amount), bool(r.sent_back))
            for r in self.rows
        ]


def test_two_taxes_of_the_sender_that_are_one_here_are_added_up(monkeypatch) -> None:
    """D-2365: 7.50 on 100 and 15.00 on 200, both known here as VAT: 22.50 on 300.
    The same call again adds nothing; what is taken back stays an entry of its
    own, added up too."""
    register, tenant = _Sets(monkeypatch), uuid4()
    first = ["NGN", "2026-03-10", "VAT", "standard", "0.075", "output", False]
    figures = [[*first, "100", "7.50", "0"], [*first, "200", "15.00", "0"]]
    now = datetime(2026, 3, 11, tzinfo=UTC)

    def record(ref: str, said: list) -> tuple[bool, str]:
        return sent.record(register, tenant, source_ref=ref, figures=said, now=now)

    for _again in range(2):
        assert record("total:a", figures) == (True, "")
        assert register.said() == [("300", "22.50", False)]
    (row,) = register.rows
    assert [str(line.tax_amount) for line in row.components[0].lines] == ["22.50"]

    back = [[*figure[:6], True, *figure[7:]] for figure in figures]
    assert record("total:a:left-out", back) == (True, "")
    assert register.said() == [("300", "22.50", False), ("300", "22.50", True)]


def test_one_call_keeps_apart_what_is_not_one_tax(monkeypatch) -> None:
    """Another day, and a sale beside what is taken back of one: as before."""
    register = _Sets(monkeypatch)
    where = ["VAT", "standard", "0.075", "output"]
    figures = [
        ["NGN", "2026-03-10", *where, False, "100", "7.50", "0"],
        ["NGN", "2026-03-10", *where, True, "40", "3.00", "0"],
        ["NGN", "2026-03-11", *where, False, "200", "15.00", "0"],
    ]
    now = datetime(2026, 3, 12, tzinfo=UTC)
    said = {"source_ref": "total:b", "figures": figures, "now": now}
    assert sent.record(register, uuid4(), **said) == (True, "")
    assert register.said() == [
        ("100", "7.50", False),
        ("40", "3.00", True),
        ("200", "15.00", False),
    ]
