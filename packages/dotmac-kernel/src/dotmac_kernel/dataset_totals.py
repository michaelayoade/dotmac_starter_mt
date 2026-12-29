"""Counts and totals of a declared data object, added up by the database.

The records counted are the ones ``_QueryReader.filtered_query`` gives: the
organisation, the audience, own records, records seen through parents, filters
and period are the reader's own condition, never a second one beside it. Each
field grouped or added needs its right and its place on the list, as on any
other road. Amounts are per currency and never added together."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    QueryRefused,
    _plain,
    _QueryReader,
    for_company,
)
from dotmac_kernel.datasets import ColumnType, Dataset, DatasetQuery, Use


class TooManyLines(QueryRefused):
    """More groups than the report shows; narrow the filters or the period."""


@dataclass(slots=True)
class Line:
    """The records of one group (``None`` when nothing is grouped)."""

    group: object = None
    count: int = 0
    #: ``(field, currency)`` -> sum; the currency is empty for a plain number.
    sums: dict[tuple[str, str], Decimal] = field(default_factory=dict)


def report_totals(
    db: Session,
    scope: TenantScope,
    data: Dataset,
    query: DatasetQuery,
    *,
    totals: Sequence[str] = (),
    group_by: str = "",
    most_lines: int = 2000,
) -> list[Line]:
    """One line per value of ``group_by``, or one line for everything, read in a
    single statement so counts and sums agree."""
    reader = data.reader
    if not isinstance(reader, _QueryReader):
        raise QueryRefused(f"{data.code}: only declared data is added up here")
    viewer = query.viewer
    if not viewer.holds(data.permission):
        raise QueryRefused(f"{data.code} needs a permission")
    for name in query.filters:
        if not all(viewer.holds(right) for right in data.filter_rights(name)):
            raise QueryRefused(f"filter {name!r} needs a permission")
    columns = {column.name: column for column in data.columns}

    def readable(name: str):
        if name not in reader.fields:
            raise QueryRefused(f"{data.code}: {name!r} is not a field to add up")
        reader._permitted(viewer, name)
        reader._on_road(name, Use.LIST)
        return reader.fields[name].expression

    keys = {}
    if group_by:
        if data.private_field(group_by):
            raise QueryRefused(f"{data.code}: nothing is grouped by a private field")
        keys[group_by] = readable(group_by)
    units: dict[str, str] = {}
    sums = []
    for name in totals:
        expression = readable(name)
        unit = reader.currencies.get(name)
        if unit:
            units[name] = unit
            keys.setdefault(unit, readable(unit))
        elif columns[name].type == ColumnType.MONEY:
            raise QueryRefused(f"{data.code}: {name!r} names no currency")
        sums.append(func.sum(expression))
    reader.record_totals(scope, viewer, query.filters)
    matching = reader.filtered_query(scope, query)
    labelled = [value.label(f"k{i}") for i, value in enumerate(keys.values())]
    statement = matching.with_only_columns(
        *labelled,
        func.count().label("records"),
        *(total.label(f"t{i}") for i, total in enumerate(sums)),
    )
    if keys:
        statement = statement.group_by(*keys.values()).order_by(*keys.values())
    bounded = reader._one_table(statement).limit(most_lines + 1)
    found = db.execute(for_company(bounded, db, scope.tenant_id, query.moment)).all()
    if len(found) > most_lines:
        raise TooManyLines(f"more than {most_lines} lines")
    place = {name: i for i, name in enumerate(keys)}
    lines: dict[object, Line] = {}
    for row in found:
        if not row.records:
            continue
        group = _plain(row[place[group_by]]) if group_by else None
        line = lines.setdefault(group, Line(group))
        line.count += row.records
        for i, name in enumerate(totals):
            value = row._mapping[f"t{i}"]
            if value is None:
                continue
            unit = units.get(name)
            said = str(_plain(row[place[unit]]) or "") if unit else ""
            line.sums[(name, said)] = line.sums.get((name, said), Decimal(0)) + Decimal(
                str(value)
            )
    return list(lines.values())


__all__ = ["Line", "TooManyLines", "report_totals"]
