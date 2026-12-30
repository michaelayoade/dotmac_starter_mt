"""A journal from a file is taken whole (E81, D-1388). Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import hand_journals, service
from dotmac_accounting.contracts import PeriodStatus
from dotmac_imports import definitions
from dotmac_imports.contracts import RowRejected
from dotmac_kernel.doctype_resource import FileRefusal, FileTaken
from dotmac_kernel.testing.stand_ins import stand_in

_CTX = SimpleNamespace(db=None, tenant_id=uuid4())


@pytest.fixture()
def books(monkeypatch) -> SimpleNamespace:
    """The company keeps NGN; the month, the setting and the journal that stands
    here are said by the case."""
    held = SimpleNamespace(
        status=PeriodStatus.OPEN, needs_open=True, here=None, before=""
    )
    monkeypatch.setattr(
        hand_journals,
        "before_the_books",
        stand_in(hand_journals.before_the_books, lambda *a: held.before),
    )
    monkeypatch.setattr(
        hand_journals,
        "entry_here",
        stand_in(hand_journals.entry_here, lambda *a, **k: held.here),
    )
    monkeypatch.setattr(
        hand_journals,
        "_functional_currency",
        stand_in(hand_journals._functional_currency, lambda *a: "NGN"),
    )
    monkeypatch.setattr(hand_journals, "resolve", lambda *a, **k: held.needs_open)
    monkeypatch.setattr(
        service,
        "_period_for_date",
        stand_in(
            service._period_for_date, lambda *a: SimpleNamespace(status=held.status)
        ),
    )
    return held


def _lines(*sides: tuple[str, str]) -> list:
    return [
        ("journal_line", {"account_id": str(uuid4()), "debit": d, "credit": c})
        for d, c in sides
    ]


_GOOD = _lines(("100", ""), ("", "100"))
_HEAD = {"posting_date": "2026-12-27", "currency_code": "NGN"}


def _code(journal: dict, lines: list) -> str | None:
    said = hand_journals.whole_journal(_CTX, journal, lines)
    assert said is None or isinstance(said, FileRefusal)
    return None if said is None else said.code


def test_a_balanced_journal_of_an_open_month_is_taken(books) -> None:
    assert _code(_HEAD, _GOOD) is None


@pytest.mark.parametrize(
    ("lines", "code"),
    [
        (_lines(("100", "")), "two_lines"),
        (_lines(("100", ""), ("", "99.99")), "not_balanced"),
        (_lines(("100", "100"), ("", "100")), "one_side"),
        (_lines(("", ""), ("", "100")), "one_side"),
        (_lines(("-100", ""), ("", "100")), "one_side"),
        # it balances, and was kept as it came (D-2493)
        (_lines(("10.005", ""), ("", "10.005")), "not_exact"),
        (_lines(("ten", ""), ("", "10")), "not_exact"),
    ],
)
def test_what_a_file_may_not_bring(books, lines, code) -> None:
    assert _code(_HEAD, lines) == code


@pytest.mark.parametrize("status", [PeriodStatus.SOFT_CLOSED, PeriodStatus.LOCKED])
def test_a_month_that_is_not_open(books, status) -> None:
    books.status = status
    assert _code(_HEAD, _GOOD) == "month_closed"
    books.needs_open = False
    assert _code(_HEAD, _GOOD) is None


def test_an_amount_is_exact_in_the_currency_of_the_row(books) -> None:
    halves = _lines(("10.50", ""), ("", "10.50"))
    assert _code({**_HEAD, "currency_code": "JPY"}, halves) == "not_exact"
    assert _code({**_HEAD, "currency_code": "XX"}, halves) == "not_exact"
    assert _code({**_HEAD, "currency_code": ""}, halves) is None, "the company's own"


def test_a_foreign_currency_says_its_rate(books) -> None:
    foreign = {**_HEAD, "currency_code": "USD"}
    assert _code(foreign, _GOOD) == "rate_needed"
    assert _code({**foreign, "given_rate": "1500"}, _GOOD) is None


def test_one_of_before_the_books_is_refused(books) -> None:
    """D-2535: also where a person says that it is another entry."""
    books.before = "The books begin on 1 January 2027."
    assert _code(_HEAD, _GOOD) == "before_books"
    assert _code({**_HEAD, "another_entry": "Another"}, _GOOD) == "before_books"


def test_one_that_stands_here_is_held_and_named(books) -> None:
    books.here = "JV-000012"
    said = hand_journals.whole_journal(_CTX, _HEAD, _GOOD)

    assert isinstance(said, FileRefusal)
    assert (said.code, said.field) == ("same_entry_here", "another_entry")
    assert "journal JV-000012" in said.message
    assert "Why it is another entry" in said.message, "it says where to answer"
    assert len(said.message) <= 200, "the check cuts a longer one off"


def test_a_person_says_that_it_is_another_entry(books) -> None:
    books.here = "JV-000012"
    head = {**_HEAD, "another_entry": " A second week of rent "}
    said = hand_journals.whole_journal(_CTX, head, _GOOD)

    assert isinstance(said, FileTaken)
    assert dict(said.record) == _HEAD, "no field of the form has this name"
    assert list(said.lines) == [line for _, line in _GOOD]
    assert said.written == {"another_entry": "A second week of rent"}


def test_the_reason_lets_nothing_else_in(books) -> None:
    head = {**_HEAD, "another_entry": "Another"}
    assert _code(head, _lines(("100", ""), ("", "99"))) == "not_balanced"
    books.status = PeriodStatus.LOCKED
    assert _code(head, _GOOD) == "month_closed"


def test_what_balances_balances_in_the_company_currency_too() -> None:
    lines = tuple(
        SimpleNamespace(debit=Decimal(d), credit=Decimal(c))
        for d, c in (("0.01", "0"), ("0.01", "0"), ("0", "0.02"))
    )
    figures = service._functional(lines, Decimal("0.3333337"))

    assert sum(d for d, _ in figures) == sum(c for _, c in figures)


def test_the_refusal_names_the_row_of_the_line() -> None:
    part = SimpleNamespace(
        prefix="journal_line__",
        resource=SimpleNamespace(
            model=SimpleNamespace(__kind__=SimpleNamespace(code="journal_line"))
        ),
    )
    owner = SimpleNamespace(
        whole_file=lambda ctx, head, lines: FileRefusal("one_side", "No", "debit", 1)
    )

    with pytest.raises(RowRejected) as refused:
        definitions._whole(_CTX, owner, {}, [(part, [{}, {}], [4, 7])], 4)

    assert refused.value.issue.row == 7
    assert refused.value.issue.field == "journal_line__debit"
