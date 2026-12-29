"""An asset back in use keeps every month it is owed (D-1375, D-1421, F-423):
a month is left out only where it stood still the whole of it in a status the
company doesn't write off. 10,000 a month. Written new, not run.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_assets import actions, books, settings
from dotmac_assets.writeoff import YearlyOf, YearRule


def _book(through: date, **more: object) -> SimpleNamespace:
    said: dict[str, object] = {
        "id": "book",
        "asset_id": "asset",
        "book_kind_id": None,
        "status": "active",
        "yearly": None,
        "cost": Decimal("600000.00"),
        "written_off": Decimal(0),
        "residual_value": Decimal(0),
        "months": 60,
        "months_taken": 0,
        "method": "straight_line",
        "currency_code": "NGN",
        "start_on": date(2025, 1, 1),
        "written_through": through,
    }
    return SimpleNamespace(**{**said, **more})


class _History:
    """The asset's history lines, newest first."""

    def __init__(self, *said: tuple[str, date]) -> None:
        self.said = sorted(said, key=lambda line: line[1], reverse=True)

    def execute(self, query: object) -> list[tuple[str, date]]:
        return self.said


@pytest.fixture
def off(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The keys of the switches that are off."""
    said: set[str] = set()
    monkeypatch.setattr(
        books,
        "resolve",
        lambda db, spec, *, tenant_id: False if spec.key in said else spec.default,
    )
    monkeypatch.setattr(books, "company_day", lambda db, tenant_id, at: at)
    return said


def _asset(state: str) -> SimpleNamespace:
    return SimpleNamespace(id="asset", tenant_id="tenant", state=state)


def _taken(book: SimpleNamespace, through: date) -> Decimal:
    return books.periods_due(book, through)[0]


_OUT = settings.WRITE_OFF_OUT_OF_SERVICE.key


@pytest.mark.parametrize(
    ("last_run", "out", "back", "run", "on_takes", "off_takes"),
    [
        # out and back in neighbouring months: none stood whole
        (
            date(2026, 9, 1),
            date(2026, 10, 5),
            date(2026, 11, 5),
            date(2026, 11, 1),
            "20000",
            "20000",
        ),
        # December to February stood; the months in use before stay owed
        (
            date(2026, 8, 1),
            date(2026, 11, 20),
            date(2027, 3, 3),
            date(2027, 3, 1),
            "70000",
            "40000",
        ),
    ],
)
@pytest.mark.parametrize("switch", ["on", "off"])
def test_only_whole_months_of_standing_still_are_left_out(
    off: set[str],
    switch: str,
    last_run: date,
    out: date,
    back: date,
    run: date,
    on_takes: str,
    off_takes: str,
) -> None:
    if switch == "off":
        off.add(_OUT)
    book = _book(last_run)
    history = _History(("in_service", date(2025, 1, 1)), ("out_of_service", out))

    books.moves_to(history, _asset("out_of_service"), [book], "in_service", back)

    assert _taken(book, run) == Decimal(on_takes if switch == "on" else off_takes)


def test_it_stood_still_from_the_first_status_that_is_not_written_off(
    off: set[str],
) -> None:
    # faulty is written off, in repair is not
    off.add(settings.WRITE_OFF_UNDER_REPAIR.key)
    book = _book(date(2026, 10, 1))
    history = _History(
        ("in_service", date(2025, 1, 1)),
        ("faulty", date(2026, 11, 8)),
        ("under_repair", date(2027, 1, 10)),
    )

    books.moves_to(
        history, _asset("under_repair"), [book], "in_service", date(2027, 3, 3)
    )

    # November, December, January and March; February stood whole
    assert _taken(book, date(2027, 3, 1)) == Decimal("40000")


def test_two_statuses_not_written_off_are_one_stretch(off: set[str]) -> None:
    off.update({_OUT, settings.WRITE_OFF_FAULTY.key})
    book = _book(date(2026, 8, 1))
    history = _History(
        ("in_service", date(2025, 1, 1)),
        ("out_of_service", date(2026, 9, 2)),
        ("faulty", date(2026, 12, 2)),
    )

    books.moves_to(history, _asset("faulty"), [book], "in_service", date(2027, 2, 3))

    # October to January stood: September and February are taken
    assert _taken(book, date(2027, 2, 1)) == Decimal("20000")


@pytest.mark.parametrize(("switch", "takes"), [("on", "50000"), ("off", "20000")])
def test_a_reversed_run_from_before_the_standstill(
    off: set[str], monkeypatch: pytest.MonkeyPatch, switch: str, takes: str
) -> None:
    if switch == "off":
        off.add(_OUT)
    book = _book(date(2026, 11, 1), written_off=Decimal("10000"), months_taken=1)
    history = _History(
        ("in_service", date(2025, 1, 1)), ("out_of_service", date(2026, 11, 20))
    )
    books.moves_to(
        history, _asset("out_of_service"), [book], "in_service", date(2027, 3, 3)
    )
    line = SimpleNamespace(
        book_id="book",
        amount=Decimal("10000"),
        months_taken_before=0,
        through_before=date(2026, 10, 1),
    )
    monkeypatch.setattr(actions, "_session", lambda record: None)
    monkeypatch.setattr(actions, "_lines", lambda db, tenant_id, run_id: [line])
    rows = {
        actions.AssetBook: [book],
        actions.Asset: [_asset("in_service")],
    }
    run = SimpleNamespace(id="run", tenant_id="tenant", month=date(2026, 11, 1))

    actions._undo_run(SimpleNamespace(all=rows.__getitem__), run, None, None)

    assert _taken(book, date(2027, 3, 1)) == Decimal(takes)


@pytest.mark.parametrize(("switch", "years"), [("on", 3), ("off", 2)])
def test_a_book_by_the_year_leaves_out_only_whole_years(
    off: set[str], switch: str, years: int
) -> None:
    if switch == "off":
        off.add(_OUT)
    rule = YearRule(yearly_percent=Decimal(20), yearly_of=YearlyOf.COST)
    book = _book(
        date(2025, 12, 1),
        yearly=rule.held(),
        written_off=Decimal("120000"),
        months_taken=1,
    )
    history = _History(
        ("in_service", date(2025, 1, 1)), ("out_of_service", date(2026, 2, 9))
    )

    books.moves_to(
        history, _asset("out_of_service"), [book], "in_service", date(2028, 3, 4)
    )

    amount, taken = books.periods_due(book, date(2028, 12, 1))
    assert (amount, taken) == (Decimal("120000") * years, years)


def test_the_first_time_in_use_starts_the_book(off: set[str]) -> None:
    book = _book(date(2025, 1, 1), start_on=None, written_through=None)

    books.moves_to(
        _History(), _asset("registered"), [book], "in_service", date(2027, 3, 3)
    )

    assert (book.start_on, book.written_through) == (
        date(2027, 3, 3),
        date(2027, 2, 1),
    )


def test_a_report_of_a_fault_says_from_and_to(
    off: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[dict[str, object]] = []
    monkeypatch.setattr(actions, "_session", lambda record: _History())
    monkeypatch.setattr(actions, "_event", lambda db, **said: lines.append(said))
    locked = SimpleNamespace(all=lambda model: [], actor_id="job")
    value = SimpleNamespace(day=date(2027, 3, 3), reason="")
    rule = actions._marked("asset_reported_faulty", actions.AssetState.FAULTY)

    rule(locked, _asset("in_service"), value, None)

    [line] = lines
    assert (line["previous_state"], line["new_state"]) == ("in_service", "faulty")
