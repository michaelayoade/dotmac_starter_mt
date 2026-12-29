"""A measure a module declares, and the one way it is read.

A measure names a data object holding one line per thing measured, dated by the
measured moment, with the record behind each line. Its owner contributes it to
``reporting.measures`` and names ``reporting`` in ``works_with``; a module that
isn't loaded has no measure, and what wasn't measured is never zero.

A line's person is who did it then and its team whose work it was then, never
today's holder; what a rule or a set's actor did, nobody did (by itself; an
owner leaves the person empty when ``command_guard.under_a_rule()``);
``person_id`` is the party's id, never an employee number.
Reading anybody else's figure takes the data's ``sees_all``.

The data is read for the list road, so a marked data object marks the measure's
fields for it. Whose, which team and the fixed values are asked of the data as
its filters: it declares one for each.

One measure divided by another, a backlog (a state, not something that happened
in a period) and "within N days" before N days are over are not measured here:
the value stays empty, never good.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session
from sqlalchemy.sql import visitors
from sqlalchemy.sql.schema import Column

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    installed_datasets,
)
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import STAFF, Dataset, DatasetQuery, Use, Viewer
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.person_now import service_actor_ids
from dotmac_kernel.settings_resolver import SettingSpec, resolve
from dotmac_kernel.waiting import my_team

#: ``(domain, key)`` of reporting's setting: below this many cases an average or
#: a share shows only their number.
FEW_CASES_SETTING: Final = ("reporting", "measures.few_cases")
#: The extension point reporting owns.
MEASURES_POINT: Final = "reporting.measures"
OPERATIONS: Final = ("count", "sum", "average", "median", "slowest_tenth", "share")
UNITS: Final = ("count", "hours", "minutes", "days", "share", "rating", "money")
#: From this many lines on a figure is refused: never one worked out from a part.
MOST_LINES: Final = 20000
_PAGE: Final = 500


class MeasureRefused(Exception):
    """Why a figure is not given. ``export``: the data to take as a file
    instead."""

    def __init__(self, message: str, export: str = "") -> None:
        super().__init__(message)
        self.export = export


@dataclass(frozen=True, slots=True)
class Measure:
    #: ``module.name``.
    code: str
    label: str
    #: Exactly what is counted, in one or two sentences.
    meaning: str
    #: Columns ``id``, ``at``, ``record_kind``, ``record`` and the named ones.
    dataset: str
    operation: str
    unit: str
    #: ``None``: neither way is better.
    higher_is_better: bool | None
    value: str = ""
    #: Empty: not a figure about staff.
    person: str = "person_id"
    team: str = "team_id"
    split_by: tuple[str, ...] = ()
    #: Fixed values a line must have.
    where: Mapping[str, str] = field(default_factory=dict)
    #: With ``money``: the column naming each line's currency.
    currency: str = ""
    #: With ``share``: the column a share by weight is of (sum of ``value`` over
    #: sum of ``of``); empty: ``value`` is a yes/no column.
    of: str = ""
    #: The state at the end of the last day, not what happened in the period:
    #: it is shown as of that day, with the change since the day before and each
    #: part of its first split, also among one's own figures by who may read it.
    standing: bool = False
    #: From fewer lines than this setting says no figure is given, only how many.
    fewest: SettingSpec[int] | None = None

    def __post_init__(self) -> None:
        if self.standing and (self.person or self.team or not self.split_by):
            raise ValueError(f"{self.code}: a backlog is split and nobody's own")
        module, dot, name = self.code.partition(".")
        if not (module and dot and name):
            raise ValueError(f"{self.code}: a measure's code is 'module.name'")
        if not self.meaning.strip():
            raise ValueError(f"{self.code}: say exactly what is measured")
        if self.operation not in OPERATIONS or self.unit not in UNITS:
            raise ValueError(f"{self.code}: unknown operation or unit")
        if (self.operation != "count") != bool(self.value):
            raise ValueError(f"{self.code}: every operation but count names a value")
        if (self.unit == "money") != bool(self.currency):
            raise ValueError(f"{self.code}: money, and only money, names its currency")
        if self.unit == "money" and self.operation in ("count", "share"):
            raise ValueError(f"{self.code}: money is summed or its figure taken")
        if self.of and self.operation != "share":
            raise ValueError(f"{self.code}: only a share is of something")

    def columns(self) -> tuple[str, ...]:
        """Every column the measure reads of its data."""
        named = ("id", "at", "record_kind", "record", self.value, self.of)
        named += (self.currency, self.person, self.team, *self.where, *self.split_by)
        return tuple(dict.fromkeys(name for name in named if name))

    def filtered_by(self) -> tuple[str, ...]:
        """The filters its data declares for it."""
        return tuple(n for n in (self.person, self.team, *self.where) if n)


@dataclass(frozen=True, slots=True)
class Behind:
    """One measured line and the record it can be explained by."""

    record_kind: str
    record: str
    at: datetime
    value: Decimal | None
    person_id: UUID | None
    team_id: UUID | None
    currency: str = ""
    of: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Part:
    """The figure of the lines with one value of the split column (empty when
    not split), in one currency (empty when not money)."""

    value: str
    figure: Decimal | None
    number: int
    currency: str = ""


@dataclass(frozen=True, slots=True)
class Reading:
    measure: Measure
    #: ``None``: nothing was measured (a count is then 0), or the lines are in
    #: more than one currency, which are never added together: see ``amounts``.
    value: Decimal | None
    number: int
    lines: tuple[Behind, ...]
    currency: str = ""
    #: Money: one for each currency. Else empty.
    amounts: tuple[Part, ...] = ()
    #: One for each value (and currency) of the column asked to split by.
    parts: tuple[Part, ...] = ()


def measures() -> tuple[Measure, ...]:
    """The measures of the modules that are loaded, by code; none where the
    module that owns the point isn't in the app."""
    try:
        entries = active_contributions(MEASURES_POINT)
    except ContributionError:
        return ()
    found = (entry for entry in entries if isinstance(entry, Measure))
    return tuple(sorted(found, key=lambda measure: measure.code))


def figure(
    operation: str, values: list[Decimal], of: Sequence[Decimal] = ()
) -> Decimal | None:
    """The figure of the measured values; for ``share`` they are 0 or 1, or
    with ``of`` the part of each of its whole."""
    if operation == "count":
        return Decimal(len(values))
    if not values:
        return None
    if operation == "sum":
        return sum(values, Decimal(0))
    if operation == "share" and of:
        whole = sum(of, Decimal(0))
        return sum(values, Decimal(0)) / whole if whole else None
    if operation in ("average", "share"):
        return sum(values, Decimal(0)) / len(values)
    ordered = sorted(values)
    if operation == "median":
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2
    # nearest rank: nine tenths took this long or less
    return ordered[(9 * len(ordered) + 9) // 10 - 1]


def _columns(expression: Any) -> set[tuple[str, str]]:
    clause = getattr(expression, "__clause_element__", lambda: expression)()
    return {
        (found.table.fullname, found.name)
        for found in visitors.iterate(clause)
        if isinstance(found, Column)
    }


def check_measure(measure: Measure, data: Dataset) -> str:
    """Why this declaration does not fit its data, or "". Asked at the start."""
    if not data.dated:
        return "its data is not dated"
    names = {column.name for column in data.columns}
    for name in measure.columns():
        if name not in names:
            return f"its data has no column {name!r}"
        if name != data.key and not data.allows(name, Use.LIST):
            return f"the column {name!r} is not marked for the list"
    filters = {item.name for item in data.filters}
    for name in measure.filtered_by():
        if name not in filters:
            return f"its data declares no filter {name!r}"
    # Who only sees their own must see by who did it, or work handed over
    # leaves the figure of the person who did it. A reader written by hand
    # states no rule that could be read here.
    own = getattr(data.reader, "own", None)
    fields = getattr(data.reader, "fields", None)
    if measure.person and own is not None and fields is not None:
        rule = own(Viewer(UUID(int=1), lambda code: False, STAFF))
        person = _columns(fields[measure.person].expression)
        if rule is None or not person & _columns(rule):
            return f"its own-records rule does not go by {measure.person!r}"
    return ""


def read(
    db: Session,
    tenant_id: UUID,
    viewer: Viewer,
    code: str,
    *,
    first: date,
    last: date,
    zone: tzinfo,
    person_id: UUID | None = None,
    team_id: UUID | None = None,
    split: str = "",
) -> Reading:
    """One measure over the days ``first`` to ``last``, both included, for one
    person, one team or (neither given) everybody. ``zone`` is the company's:
    it says which day a moment is in. ``split`` names one of ``split_by``."""
    reading = _read(
        db,
        tenant_id,
        viewer,
        code,
        first=first,
        last=last,
        zone=zone,
        person_id=person_id,
        team_id=team_id,
        split=split,
    )
    return _enough(db, tenant_id, reading)


def _read(
    db: Session,
    tenant_id: UUID,
    viewer: Viewer,
    code: str,
    *,
    first: date,
    last: date,
    zone: tzinfo,
    person_id: UUID | None = None,
    team_id: UUID | None = None,
    split: str = "",
) -> Reading:
    """``read`` before "too few": a team's figure counts everybody's lines."""
    measure = next((m for m in measures() if m.code == code), None)
    if measure is None:
        raise MeasureRefused("there is no such measure here")
    data = next((d for d in installed_datasets() if d.code == measure.dataset), None)
    if data is None or not data.dated or not viewer.holds(data.permission):
        raise MeasureRefused("this figure is not available to you")
    if (person_id and not measure.person) or (team_id and not measure.team):
        raise MeasureRefused("this figure isn't kept by that")
    if split and split not in measure.split_by:
        raise MeasureRefused("this figure isn't split by that")
    own = person_id is not None and person_id == viewer.person_id and team_id is None
    if measure.person and (not own or split == measure.person):
        if data.sees_all is None or not viewer.holds(data.sees_all):
            raise MeasureRefused("you may only see your own figure")
    # by nobody: a figure of only one's own rows would pass for everybody's
    if not measure.person and data.sees_all and not viewer.holds(data.sees_all):
        raise MeasureRefused("this figure needs the right to see every record")
    filters = dict(measure.where)
    if person_id:
        filters[measure.person] = str(person_id)
    if team_id:
        filters[measure.team] = str(team_id)
    wanted = tuple(dict.fromkeys(n for n in (*_used(measure), split) if n))
    query = DatasetQuery(
        viewer,
        wanted,
        filters,
        None,
        _PAGE,
        first,
        last,
        zone=zone,
        road=Use.LIST,
    )
    lines: list[Behind] = []
    splits: list[str] = []
    scope = TenantScope(tenant_id)
    try:
        if data.reader.count(db, scope, query) >= MOST_LINES:
            if measure.standing:  # as it stands on a day: no shorter period helps
                raise MeasureRefused("this list is too long to add up here", data.code)
            raise MeasureRefused("too many lines: choose a shorter period")
        after = None
        while True:
            page = data.reader.page(db, scope, replace(query, after=after))
            for row in page.rows:
                value = _number(row.get(measure.value)) if measure.value else None
                of = _number(row.get(measure.of)) if measure.of else None
                if (measure.value and value is None) or (measure.of and of is None):
                    continue  # not measured
                lines.append(
                    Behind(
                        str(row["record_kind"]),
                        str(row["record"]),
                        row["at"],
                        value,
                        _id(row.get(measure.person)) if measure.person else None,
                        _id(row.get(measure.team)) if measure.team else None,
                        str(row.get(measure.currency) or "")
                        if measure.currency
                        else "",
                        of,
                    )
                )
                said = row.get(split) if split else None
                splits.append("" if said is None else str(said))
            after = page.next
            if after is None:
                break
    except (QueryRefused, DomainError) as refused:
        raise MeasureRefused(str(refused)) from refused

    if measure.person:
        nobody = service_actor_ids(db, tenant_id)
        splits = [
            "" if split == measure.person and line.person_id in nobody else key
            for key, line in zip(splits, lines, strict=True)
        ]
        lines = [
            replace(line, person_id=None) if line.person_id in nobody else line
            for line in lines
        ]

    grouped: dict[tuple[str, str], list[Behind]] = {}
    for key, line in zip(splits, lines, strict=True):
        grouped.setdefault((key, line.currency), []).append(line)
    parts = tuple(_part(measure, *k, chosen) for k, chosen in sorted(grouped.items()))
    return _reading(measure, lines, parts if split else ())


def _enough(db: Session, tenant_id: UUID, reading: Reading) -> Reading:
    """Too few to say something: the number stands, nothing is made of them."""
    fewest = reading.measure.fewest
    if fewest is None or reading.number >= resolve(db, fewest, tenant_id=tenant_id):
        return reading
    return replace(reading, value=None, lines=(), parts=(), amounts=())


def _part(measure: Measure, key: str, currency: str, chosen: list[Behind]) -> Part:
    values = [line.value for line in chosen if line.value is not None]
    ofs = [line.of for line in chosen if line.of is not None]
    found = (
        Decimal(len(chosen))
        if measure.operation == "count"
        else figure(measure.operation, values, ofs)
    )
    return Part(key, found, len(chosen), currency)


def _reading(
    measure: Measure, lines: list[Behind], parts: tuple[Part, ...] = ()
) -> Reading:
    """The figure of these lines: each currency by itself."""
    currencies = sorted({line.currency for line in lines}) if measure.currency else []
    amounts = tuple(
        _part(measure, "", money, [line for line in lines if line.currency == money])
        for money in currencies
    )
    if len(amounts) > 1:
        value, currency = None, ""
    else:
        value = _part(measure, "", "", lines).figure
        currency = currencies[0] if currencies else ""
    return Reading(measure, value, len(lines), tuple(lines), currency, amounts, parts)


#: Lets who leads a team see that team's figures without the data's
#: ``sees_all``; reporting declares it.
TEAM_FIGURES_RIGHT: Final = "reporting.team_figures.read"
#: A team larger than this is not read person by person.
MOST_IN_A_TEAM: Final = 200


def may_read_team(measure: Measure, viewer: Viewer) -> bool:
    """Whether ``read_team`` would give this person their team's figure."""
    data = next((d for d in installed_datasets() if d.code == measure.dataset), None)
    if data is None or not data.dated or not viewer.holds(data.permission):
        return False
    if data.sees_all is None:  # nobody sees others' lines, or everybody does
        return not measure.person and viewer.holds(TEAM_FIGURES_RIGHT)
    return viewer.holds(data.sees_all) or viewer.holds(TEAM_FIGURES_RIGHT)


def read_team(
    ctx: ListContext,
    viewer: Viewer,
    code: str,
    *,
    first: date,
    last: date,
    zone: tzinfo,
) -> Reading:
    """One figure for the whole of the team the asking person leads, never one
    beside another: a measure about people of those they lead today, another of
    the teams they lead. Who those are is asked here (``my_team``), never taken
    from the caller: only for them does the right to team figures stand in for
    the data's ``sees_all``."""
    measure = next((m for m in measures() if m.code == code), None)
    if measure is None:
        raise MeasureRefused("there is no such measure here")
    if viewer.person_id != UUID(ctx.actor_id) or not may_read_team(measure, viewer):
        raise MeasureRefused("this figure is not available to you")
    team = my_team(ctx)
    if measure.person:
        asked = [{"person_id": one} for one in sorted(team.led, key=str)]
    elif measure.team:
        asked = [{"team_id": one} for one in sorted(team.led_teams, key=str)]
    else:
        asked = []
    if not asked or len(asked) > MOST_IN_A_TEAM:
        raise MeasureRefused("there is no team of yours to measure this by")
    data = next(d for d in installed_datasets() if d.code == measure.dataset)
    seeing = replace(
        viewer,
        holds=lambda right: right == data.sees_all or viewer.holds(right),
    )
    lines: list[Behind] = []
    for whose in asked:
        lines += _read(
            ctx.db,
            ctx.tenant_id,
            seeing,
            code,
            first=first,
            last=last,
            zone=zone,
            **whose,
        ).lines
        if len(lines) >= MOST_LINES:
            raise MeasureRefused("too many lines: choose a shorter period")
    return _enough(ctx.db, ctx.tenant_id, _reading(measure, lines))


def may_read(measure: Measure, viewer: Viewer, *, own: bool) -> bool:
    """Whether ``read`` would give this person the figure by their rights: with
    ``own`` their own, else everybody's. A page leaves out what this refuses, and
    says why for any other refusal."""
    data = next((d for d in installed_datasets() if d.code == measure.dataset), None)
    if data is None or not data.dated or not viewer.holds(data.permission):
        return False
    if own:
        return bool(measure.person) and viewer.person_id is not None
    if measure.person:
        return data.sees_all is not None and viewer.holds(data.sees_all)
    return data.sees_all is None or viewer.holds(data.sees_all)


def period_of(said: str, today: date, span: int = 30) -> tuple[date, date]:
    """``first..last`` as typed; what is left out is filled from ``span``."""
    low, _, high = said.partition("..")
    try:
        last = date.fromisoformat(high) if high else today
        first = date.fromisoformat(low) if low else last - timedelta(span - 1)
    except ValueError:
        return today - timedelta(span - 1), today
    return (first, last) if first <= last else (last - timedelta(span - 1), last)


def _used(measure: Measure) -> tuple[str, ...]:
    """Columns a reading needs whether or not it is split."""
    named = (measure.value, measure.of, measure.currency, measure.person, measure.team)
    return (*named, "id", "at", "record_kind", "record", *measure.where)


def _number(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(int(value)) if isinstance(value, bool) else Decimal(str(value))


def _id(value: object) -> UUID | None:
    return None if value in (None, "") else UUID(str(value))


__all__ = [
    "FEW_CASES_SETTING",
    "MEASURES_POINT",
    "TEAM_FIGURES_RIGHT",
    "OPERATIONS",
    "UNITS",
    "Behind",
    "Measure",
    "MeasureRefused",
    "Part",
    "Reading",
    "check_measure",
    "figure",
    "may_read",
    "may_read_team",
    "measures",
    "period_of",
    "read",
    "read_team",
]
