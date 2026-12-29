"""Draws a declared ``Report``: period and filters, rows a page at a time or one
line per group, totals the database adds up over every record asked for, and the
file through the Kernel's export road. Everything is read through the data
object's own reader, so a person sees only the records and fields they may see."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlencode

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_export import kernel_export_road
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.dataset_totals import Line, TooManyLines, report_totals
from dotmac_kernel.datasets import (
    STAFF,
    ColumnType,
    Dataset,
    DatasetQuery,
    Use,
    Viewer,
)
from dotmac_kernel.display import get_request_display
from dotmac_kernel.list_export import ExportForbidden, ExportRefused
from dotmac_kernel.list_of import dataset_for
from dotmac_kernel.page_types import Report
from dotmac_kernel.templating import render
from fastapi import Request
from fastapi.responses import Response

from dotmac_staff_workspace.home_figures import amount_text
from dotmac_staff_workspace.list_runtime import make_context
from dotmac_staff_workspace.page_common import Asking, asking, private
from dotmac_staff_workspace.web import NO_STORE, not_available

_NUMBERS = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)


class _Refused(Exception):
    """``word`` names the page word that says why."""

    def __init__(self, word: str) -> None:
        super().__init__(word)
        self.word = word


@dataclass(frozen=True, slots=True)
class _Opened:
    data: Dataset
    ctx: Any
    viewer: Viewer
    columns: tuple[str, ...]
    totals: tuple[str, ...]
    #: The declared filters this person may use.
    filters: tuple[str, ...]


def _open(
    who: Asking, db: Any, tenant: Any, party: Any, page: Report
) -> _Opened | None:
    codes = {page.read}
    asked = make_context(db, tenant.id, party, who.holds, codes)
    try:
        data = dataset_for(asked, page.data)
    except QueryRefused:
        return None
    if not who.holds(data.permission):
        return None
    by_name = {c.name: c for c in data.columns}
    columns = tuple(
        name
        for name in page.columns
        if name in by_name
        and data.allows(name, Use.LIST)
        and (not by_name[name].permission or who.holds(by_name[name].permission))
    )
    totals = tuple(
        name
        for name in page.totals
        if name in columns
        and by_name[name].type in _NUMBERS
        and (
            by_name[name].type != ColumnType.MONEY
            or data.currencies.get(name) in columns
        )
    )
    filters = tuple(
        item.name
        for item in data.filters
        if item.name in page.filters
        and all(who.holds(right) for right in data.filter_rights(item.name))
    )
    rights = (
        data.permission,
        data.export_permission,
        *(c.permission for c in data.columns),
        *(right for name in filters for right in data.filter_rights(name)),
    )
    codes |= {right for right in rights if right}
    ctx = make_context(db, tenant.id, party, who.holds, codes)
    viewer = Viewer(party.id, who.holds, STAFF)
    return _Opened(data, ctx, viewer, columns, totals, filters)


def _asked(
    opened: _Opened, params: Mapping[str, str]
) -> tuple[dict[str, str], date | None, date | None]:
    """The filters and period of the address. A value that cannot be used is
    refused: it never widens the report to every record."""
    filters: dict[str, str] = {}
    for key, value in params.items():
        if not key.startswith("f.") or not value:
            continue
        name = key.removeprefix("f.")
        if name not in opened.filters or opened.data.filter_refusal(name, value):
            raise _Refused("bad_filter")
        filters[name] = value
    try:
        start, end = (
            date.fromisoformat(params[key]) if params.get(key) else None
            for key in ("from", "to")
        )
    except ValueError:
        raise _Refused("bad_filter") from None
    if (start or end) and not opened.data.dated:
        raise _Refused("bad_filter")
    if start and end and start > end:
        raise _Refused("bad_filter")
    return filters, start, end


def _cell(column: Any, value: object, display: Any) -> str:
    if value is None:
        return ""
    if column.type == ColumnType.CHOICE:
        words = {v: w.default for v, w in column.choices}
        return words.get(str(value), str(value))
    if isinstance(value, datetime) and value.utcoffset() is not None:
        value = value.astimezone(display.timezone)
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)


def _column_label(column: Any) -> str:
    return column.label or column.name.replace("_", " ").capitalize()


def _sums_text(line: Line, name: str) -> str:
    return ", ".join(
        amount_text(unit, value)
        for (field, unit), value in sorted(line.sums.items())
        if field == name
    )


def total_cards(
    data: Dataset, totals: tuple[str, ...], lines: list[Line]
) -> list[dict[str, str]]:
    """One figure per field and currency, of every record asked for."""
    by_name = {c.name: c for c in data.columns}
    return [
        {"label": _column_label(by_name[name]), "value": amount_text(unit, value)}
        for line in lines
        for (name, unit), value in sorted(line.sums.items())
        if name in totals
    ]


def record_table(
    opened: _Opened, rows: Sequence[Mapping[str, object]], display: Any
) -> dict[str, Any]:
    by_name = {c.name: c for c in opened.data.columns}
    return {
        "columns": [
            {
                "key": name,
                "label": _column_label(by_name[name]),
                "align": "end" if by_name[name].type in _NUMBERS else "",
            }
            for name in opened.columns
        ],
        "rows": [
            [
                {"text": _cell(by_name[n], row.get(n), display), "href": ""}
                for n in opened.columns
            ]
            for row in rows
        ],
    }


def group_table(
    opened: _Opened,
    group: str,
    lines: list[Line],
    words: Mapping[str, str],
    display: Any,
    params: Mapping[str, str],
    address: str,
) -> dict[str, Any]:
    """One line per value of ``group``, linked to its records when that field is
    also a filter."""
    by_name = {c.name: c for c in opened.data.columns}
    drawn = []
    for line in lines:
        value = "" if line.group is None else str(line.group)
        href = ""
        if group in opened.filters and value and f"f.{group}" not in params:
            href = f"{address}?{urlencode({**params, f'f.{group}': value})}"
        cells = [
            {"text": _cell(by_name[group], line.group, display), "href": href},
            {"text": str(line.count), "href": ""},
        ]
        cells += [{"text": _sums_text(line, n), "href": ""} for n in opened.totals]
        drawn.append(cells)
    columns = [
        {"key": group, "label": _column_label(by_name[group]), "align": ""},
        {"key": "_count", "label": words["records"], "align": "end"},
    ]
    columns += [
        {"key": n, "label": _column_label(by_name[n]), "align": "end"}
        for n in opened.totals
    ]
    return {"columns": columns, "rows": drawn}


def _query(
    request: Request,
    db: Any,
    opened: _Opened,
    filters: Mapping[str, str],
    start: date | None,
    end: date | None,
    *,
    limit: int,
    after: str | None = None,
) -> DatasetQuery:
    wanted = dict.fromkeys(opened.columns)
    if opened.data.key:
        wanted.setdefault(opened.data.key)
    return DatasetQuery(
        opened.viewer,
        tuple(wanted),
        filters,
        after,
        limit,
        start,
        end,
        zone=get_request_display(request, db).timezone,
        road=Use.LIST,
    )


def get(request: Request, page: Report, db: Any, tenant: Any, party: Any) -> Response:
    who = asking(request, db, tenant, party, page)
    opened = _open(who, db, tenant, party, page) if who else None
    if who is None or opened is None or not opened.columns:
        return not_available()
    params = {k: v for k, v in request.query_params.items() if v}
    after = params.pop("after", None)
    error, result, totals, count, more = "", None, [], 0, ""
    try:
        filters, start, end = _asked(opened, params)
        scope = TenantScope(tenant.id)
        display = get_request_display(request, db)
        every = _query(request, db, opened, filters, start, end, limit=1)
        summed = report_totals(db, scope, opened.data, every, totals=opened.totals)
        count = sum(line.count for line in summed)
        totals = total_cards(opened.data, opened.totals, summed)
        group = page.group_by if page.group_by in opened.columns else ""
        if group:
            lines = report_totals(
                db,
                scope,
                opened.data,
                every,
                totals=opened.totals,
                group_by=group,
                most_lines=page.max_lines,
            )
            result = group_table(
                opened, group, lines, who.words, display, params, who.path
            )
        else:
            shown = _query(
                request,
                db,
                opened,
                filters,
                start,
                end,
                limit=page.page_size,
                after=after,
            )
            found = opened.data.reader.page(db, scope, shown)
            result = record_table(opened, found.rows, display)
            if found.next:
                more = f"{who.path}?{urlencode({**params, 'after': found.next})}"
    except TooManyLines:
        error = who.words["too_many"]
    except _Refused as refused:
        error = who.words[refused.word]
    except QueryRefused:
        error = who.words["bad_filter"]
    by_name = {c.name: c for c in opened.data.columns}
    controls = []
    for name in opened.filters:
        item = next(f for f in opened.data.filters if f.name == name)
        column = by_name.get(name)
        if column is not None and column.type == ColumnType.CHOICE:
            options = [(v, w.default) for v, w in column.choices]
        elif item.values:
            options = [(v, v) for v in item.values]
        else:
            options = []
        controls.append(
            {
                "name": f"f.{name}",
                "label": _column_label(column)
                if column
                else name.replace("_", " ").capitalize(),
                "value": params.get(f"f.{name}", ""),
                "options": options,
            }
        )
    data = opened.data
    return private(
        render(
            request,
            "staff_workspace/report.html",
            {
                "title": who.label(page.title),
                "words": who.words,
                "address": who.path,
                "controls": controls,
                "dated": data.dated,
                "params": params,
                "error": error,
                "result": result,
                "totals": totals,
                "count": count,
                "more": more,
                "exports": bool(
                    result
                    and data.export_permission
                    and who.holds(data.export_permission)
                ),
            },
        )
    )


def post(
    request: Request, page: Report, db: Any, tenant: Any, party: Any, form: Any
) -> Response:
    """The file of the same records, through the app's export road, which checks
    the export right again and records the export."""
    who = asking(request, db, tenant, party, page)
    opened = _open(who, db, tenant, party, page) if who else None
    if who is None or opened is None or not opened.data.export_permission:
        return not_available()
    if not who.holds(opened.data.export_permission):
        return not_available()
    params = {
        k: v for k, v in form.items() if isinstance(v, str) and v and k != "after"
    }
    road = getattr(request.app.state, "list_export_road", None) or kernel_export_road
    try:
        filters, start, end = _asked(opened, params)
        result = road(
            opened.ctx,
            opened.data,
            file_type=params.get("format", "csv"),
            person_id=party.id,
            fields=opened.columns,
            filters=filters,
            ids=(),
            period_start=start,
            period_end=end,
        )
    except ExportForbidden:
        return not_available()
    except (_Refused, ExportRefused, QueryRefused):
        return Response(
            who.words["export_refused"],
            status_code=400,
            media_type="text/plain; charset=utf-8",
            headers=dict(NO_STORE),
        )
    response = Response(result.body, headers=dict(result.headers))
    response.headers.update(NO_STORE)
    return response
