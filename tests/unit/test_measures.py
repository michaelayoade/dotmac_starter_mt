"""A measure is read for who asks: their own, or with ``sees_all`` anybody's,
and what was not measured is not zero."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import ClassVar

import pytest
from dotmac_kernel import contributions, measures
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    ExtensionPoint,
    install_contributions,
)
from dotmac_kernel.datasets import (
    Dataset,
    DatasetPage,
    SourceColumn,
    SourceFilter,
    Use,
)
from dotmac_kernel.modules import ModuleManifest

REAL_MEASURES = measures.measures
ME, OTHER = uuid.uuid4(), uuid.uuid4()
DAY = date(2026, 3, 2)
MEASURE = measures.Measure(
    "made.solved",
    "Solving time",
    "Hours from opening to solved, of what the person solved.",
    "made.work",
    "average",
    "hours",
    False,
    value="hours",
    where={"kind": "resolved"},
)


def _line(number: int, person: uuid.UUID, hours: int | None, kind: str = "resolved"):
    return {
        "id": str(number),
        "at": datetime(2026, 3, 2, tzinfo=UTC),
        "record_kind": "ticket",
        "record": str(number),
        "hours": None if hours is None else Decimal(hours),
        "person_id": str(person),
        "team_id": None,
        "kind": kind,
    }


LINES = [_line(1, ME, 2), _line(2, ME, 4), _line(3, OTHER, 9), _line(4, ME, None)]


class Reader:
    """Filters as a declared reader does."""

    asked: ClassVar[list] = []

    def _rows(self, query) -> list:
        self.asked.append(query)
        return [
            row
            for row in LINES
            if all(str(row[name]) == value for name, value in query.filters.items())
        ]

    def count(self, db, scope, query) -> int:
        return len(self._rows(query))

    def page(self, db, scope, query) -> DatasetPage:
        return DatasetPage(self._rows(query), None)


@pytest.fixture(autouse=True)
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    data = SimpleNamespace(
        code="made.work",
        dated=True,
        permission="made.read",
        sees_all="made.all",
        reader=Reader(),
    )
    monkeypatch.setattr(measures, "measures", lambda: (MEASURE,))
    monkeypatch.setattr(measures, "service_actor_ids", lambda db, tenant: set())
    monkeypatch.setattr(measures, "installed_datasets", lambda: (data,))


def _read(*rights: str, **asked):
    viewer = SimpleNamespace(person_id=ME, holds=rights.__contains__)
    return measures.read(
        None,
        uuid.uuid4(),
        viewer,
        "made.solved",
        first=DAY,
        last=DAY,
        zone=UTC,
        **asked,
    )


def test_ones_own_figure_with_the_records_behind_it() -> None:
    got = _read("made.read", person_id=ME)
    assert (got.value, got.number) == (Decimal(3), 2)
    assert [line.record for line in got.lines] == ["1", "2"]


@pytest.mark.parametrize("asked", [{"person_id": OTHER}, {}])
def test_anybody_elses_takes_sees_all(asked: dict[str, uuid.UUID]) -> None:
    with pytest.raises(measures.MeasureRefused):
        _read("made.read", **asked)
    assert _read("made.read", "made.all", **asked).number >= 1


def test_nothing_measured_is_not_zero() -> None:
    got = _read("made.read", "made.all", person_id=uuid.uuid4())
    assert (got.value, got.number) == (None, 0)


@pytest.mark.parametrize(
    ("operation", "expected"),
    [("median", Decimal(5)), ("slowest_tenth", Decimal(9)), ("count", Decimal(4))],
)
def test_the_figures(operation: str, expected: Decimal) -> None:
    values = [Decimal(n) for n in (9, 4, 6, 1)]
    assert measures.figure(operation, values) == expected


def test_whose_and_the_fixed_values_are_asked_of_the_data() -> None:
    Reader.asked.clear()
    _read("made.read", person_id=ME)
    query = Reader.asked[0]
    assert query.filters == {"kind": "resolved", "person_id": str(ME)}
    assert query.road == Use.LIST


def test_a_viewer_who_is_nobody_has_no_figure_of_their_own() -> None:
    viewer = SimpleNamespace(person_id=None, holds={"made.read"}.__contains__)
    with pytest.raises(measures.MeasureRefused):
        measures.read(
            None,
            uuid.uuid4(),
            viewer,
            "made.solved",
            first=DAY,
            last=DAY,
            zone=UTC,
        )


@pytest.mark.parametrize(
    ("currencies", "value", "amounts"),
    [
        (("NGN", "NGN"), Decimal(7), [("NGN", Decimal(7))]),
        (("NGN", "USD"), None, [("NGN", Decimal(3)), ("USD", Decimal(4))]),
    ],
)
def test_money_of_two_currencies_is_never_added(
    monkeypatch: pytest.MonkeyPatch,
    currencies: tuple[str, str],
    value: Decimal | None,
    amounts: list[tuple[str, Decimal]],
) -> None:
    won = measures.Measure(
        "made.won",
        "Value won",
        "What was won.",
        "made.work",
        "sum",
        "money",
        True,
        value="amount",
        currency="currency",
        split_by=("team_id",),
    )
    rows = [
        {**_line(n, ME, 1), "amount": Decimal(amount), "currency": money}
        for n, amount, money in zip((1, 2), (3, 4), currencies, strict=True)
    ]
    monkeypatch.setattr(measures, "measures", lambda: (won,))
    monkeypatch.setattr(Reader, "_rows", lambda self, query: rows)
    viewer = SimpleNamespace(person_id=ME, holds=lambda code: True)
    got = measures.read(
        None,
        uuid.uuid4(),
        viewer,
        "made.won",
        first=DAY,
        last=DAY,
        zone=UTC,
        split="team_id",
    )
    assert got.value == value
    assert [(a.currency, a.figure) for a in got.amounts] == amounts
    assert [(p.value, p.currency) for p in got.parts] == [
        ("", money) for money in sorted(set(currencies))
    ]


def test_a_share_by_weight_is_of_the_whole() -> None:
    assert measures.figure(
        "share", [Decimal(1), Decimal(1)], [Decimal(2), Decimal(8)]
    ) == Decimal("0.2")


def test_a_declaration_that_does_not_fit_its_data_says_why() -> None:
    data = SimpleNamespace(
        dated=True,
        key="id",
        columns=[SimpleNamespace(name=n) for n in MEASURE.columns()],
        filters=[],
        allows=lambda name, road: True,
        reader=object(),
    )
    assert "filter" in measures.check_measure(MEASURE, data)
    data.filters = [SimpleNamespace(name=n) for n in MEASURE.filtered_by()]
    assert measures.check_measure(MEASURE, data) == ""
    data.columns = data.columns[1:]
    assert "column" in measures.check_measure(MEASURE, data)


def test_what_a_sets_actor_did_is_nobodys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measures, "service_actor_ids", lambda db, tenant: {OTHER})
    got = _read("made.read", "made.all")
    assert got.number == 3
    assert [line.person_id for line in got.lines] == [ME, ME, None]


def test_a_declared_measure_is_found_through_the_real_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contributed and installed as an app does it: no stand-in in between."""
    work = Dataset(
        code="made.work",
        label="Work",
        columns=tuple(
            SourceColumn(name)
            for name in ("id", "record_kind", "record", "at", "hours", "person_id")
        ),
        permission="made.read",
        reader=Reader(),
        filters=tuple(SourceFilter(name, reads=()) for name in MEASURE.filtered_by()),
        dated=True,
        key="id",
        sees_all="made.all",
    )
    owner = ModuleManifest(
        code="reporting",
        version="1.0.0",
        extension_points=(ExtensionPoint(measures.MEASURES_POINT, measures.Measure),),
    )
    made = ModuleManifest(
        code="made",
        version="1.0.0",
        works_with=("reporting",),
        datasets=(work,),
        contributions=(Contribution(measures.MEASURES_POINT, MEASURE),),
    )
    for name in ("_active", "_datasets", "_feeds", "_loaded", "_choices", "_grounds"):
        monkeypatch.setattr(contributions, name, getattr(contributions, name))
    monkeypatch.setattr(measures, "measures", REAL_MEASURES)
    install_contributions(ContributionRegistry([owner, made]))
    assert measures.measures() == (MEASURE,)
    assert _read("made.read", person_id=ME).number == 2
    # without the module that owns the point there is no measure, and no error
    install_contributions(
        ContributionRegistry([ModuleManifest(code="other", version="1.0.0")])
    )
    assert measures.measures() == ()


def test_a_figure_by_nobody_asks_for_every_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    whole = replace(MEASURE, person="", team="")
    monkeypatch.setattr(measures, "measures", lambda: (whole,))
    with pytest.raises(measures.MeasureRefused):
        _read("made.read")
    assert _read("made.read", "made.all").number == 3
