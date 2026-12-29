"""The figure pages: what a person may not have is absent, nothing measured is
never zero, and behind a figure only records they may open are shown."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel import measures
from dotmac_kernel.measures import Behind, Measure, Part, Reading
from dotmac_kernel.page_types import Measured
from dotmac_reporting import measure_lines
from dotmac_staff_workspace import measured_parts

PERSON = uuid.uuid4()
MEASURE = Measure(
    "a.hours", "Hours", "Hours to solve.", "a.lines", "average", "hours", False, "hours"
)
MONEY = Measure(
    "a.paid",
    "Paid",
    "Money paid in.",
    "a.lines",
    "sum",
    "money",
    True,
    "paid",
    currency="currency",
)
DATA = SimpleNamespace(
    code="a.lines", dated=True, permission="a.read", sees_all="a.read_all"
)


def _drawn(
    monkeypatch: pytest.MonkeyPatch,
    reading: Reading | None,
    *,
    rights: tuple[str, ...] = ("a.read",),
    whose: str = "mine",
    measure: Measure = MEASURE,
) -> Any:
    class Words:
        def __init__(self, *args: Any) -> None: ...

        def text(self, word: Any, module: str) -> str:
            return word.default

    monkeypatch.setattr(measures, "installed_datasets", lambda: (DATA,))
    for name, value in {
        "WordBook": Words,
        "measures": lambda: (measure,),
        "company_zone": lambda db, tenant: UTC,
        "resolve_value": lambda *args, **said: 5,
        "open_list": lambda *args: None,
        "figure_guard": lambda db: nullcontext(),
        "read": lambda *args, **said: reading,
    }.items():
        monkeypatch.setattr(measured_parts, name, value)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(wording_registry=None)),
        query_params={},
    )
    found = measured_parts.block(
        request,
        None,
        SimpleNamespace(id=uuid.uuid4()),
        SimpleNamespace(id=PERSON),
        Measured("figures", "Figures", whose=whose),
        lambda right: right in rights,
    )
    return found and found["figures"]


@pytest.mark.parametrize(
    ("rights", "whose"),
    [((), "mine"), (("a.read",), "all"), (("a.read",), "team")],
    ids=["no right to the data", "everybody's", "a team's"],
)
def test_without_the_right_the_figure_is_absent(
    monkeypatch: pytest.MonkeyPatch, rights: tuple[str, ...], whose: str
) -> None:
    assert _drawn(monkeypatch, None, rights=rights, whose=whose) is None


@pytest.mark.parametrize(
    ("number", "value", "shown"),
    [
        (3, Decimal(2), "Too few to say something"),
        (0, None, ""),
        (6, Decimal(0), "0 hours"),
    ],
    ids=["too few", "nothing measured", "measured as zero"],
)
def test_what_is_shown(
    monkeypatch: pytest.MonkeyPatch, number: int, value: Decimal | None, shown: str
) -> None:
    (card,) = _drawn(monkeypatch, Reading(MEASURE, value, number, ()))
    assert (card["value"], card["cases"]) == (shown, f"Cases: {number}")


def test_two_currencies_stand_beside_each_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    amounts = (Part("", Decimal(10), 1, "EUR"), Part("", Decimal(20), 1, "USD"))
    (card,) = _drawn(
        monkeypatch,
        Reading(MONEY, None, 2, (), "", amounts),
        measure=MONEY,
    )
    assert "EUR" in card["value"] and "USD" in card["value"]
    assert "30" not in card["value"]


def _line(record: str, value: int) -> Behind:
    at = datetime(2026, 3, 2, tzinfo=UTC)
    return Behind("x", record, at, Decimal(value), PERSON, None)


@pytest.fixture
def behind(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Three lines, of which one record may be opened."""
    lines = [_line("open", 1), _line("shut", 900), _line("also-shut", 901)]
    monkeypatch.setattr(measure_lines._Reader, "_lines", lambda *args: lines)
    monkeypatch.setattr(measure_lines, "viewer_of", lambda ctx: None)
    monkeypatch.setattr(
        measure_lines,
        "_openable",
        lambda *args: {("x", "open"): ("Thing: open", "/x/open")},
    )
    named = SimpleNamespace(all=lambda: [(PERSON, "Ada")])
    return SimpleNamespace(
        tenant_id=uuid.uuid4(),
        db=SimpleNamespace(execute=lambda statement: named),
    )


def test_hidden_records_are_only_a_number(behind: Any) -> None:
    reader = measure_lines._Reader()
    query = SimpleNamespace(offset=0, per_page=25)
    shown, others = reader.page(behind, query)
    assert shown["record"] == {"label": "Thing: open", "href": "/x/open"}
    assert others["record"] == {"label": "2 you can't open", "href": ""}
    assert (others["value"], others["who"], others["when"]) == ("", "", None)
    assert reader.count(behind, query) == 2
    assert "900" not in str(reader.rows(behind, query, limit=10))


def test_a_kind_the_person_may_not_read_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = SimpleNamespace(
        model=SimpleNamespace(__kind__=SimpleNamespace(code="x")),
        kind=SimpleNamespace(
            declared=SimpleNamespace(spec=SimpleNamespace(code="a.x"))
        ),
    )
    monkeypatch.setattr(measure_lines, "loaded_resources", lambda: (item,))
    monkeypatch.setattr(measure_lines, "work_seen", lambda *args: None)
    viewer = SimpleNamespace(holds=lambda right: False)
    assert measure_lines._openable(None, viewer, [_line("open", 1)]) == {}
