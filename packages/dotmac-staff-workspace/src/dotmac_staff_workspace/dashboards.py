"""Draws a declared ``Dashboard``.

Every number is read through its list's one reader for this person, so nobody
sees a figure of records they may not see, and every figure links to the same
filters on that list. A block whose list, filters or field the person may not
use is absent; one that fails reads "Unavailable" and the others stand.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from dotmac_kernel.display import company_day, get_request_display
from dotmac_kernel.doctype_resource import resource_of
from dotmac_kernel.lists import Figure, action_field_options
from dotmac_kernel.page_types import (
    Bars,
    Card,
    Dashboard,
    Latest,
    Measured,
    Series,
    periods,
)
from dotmac_kernel.templating import render
from dotmac_kernel.wording import (
    WordingError,
    load_effective_columns,
    save_personal_columns,
)
from dotmac_ui.figures import BarView
from fastapi import Request
from fastapi.responses import Response

from dotmac_staff_workspace import measured_parts
from dotmac_staff_workspace.home_figures import amount_text, figure_guard
from dotmac_staff_workspace.list_routes import Opened, list_address, open_list
from dotmac_staff_workspace.list_view import rows_view, table_columns
from dotmac_staff_workspace.page_common import asking, private, redirect
from dotmac_staff_workspace.record_parts import row_actions
from dotmac_staff_workspace.web import not_available

_log = logging.getLogger(__name__)
_MOST_BARS = 12


def _usable(opened: Opened, filters: Mapping[str, str]) -> bool:
    """Whether the list would really apply these filters for this person: else
    the number would be of more records than the block says."""
    keys = set(filters)
    return keys <= set(opened.definition.filterable_keys) and not opened.dropped(
        list(filters.items())
    )


def _read(
    opened: Opened, label: Any, filters: Mapping[str, str], total: str
) -> list[tuple[str, Any]] | None:
    """``[(currency, number)]``; ``None`` when the person may not see it."""
    reader: Any = opened.spec.reader
    if hasattr(reader, "figure"):
        every = opened.definition.build_query(search=None, filters={})
        return reader.figure(opened.ctx, every, Figure(label, dict(filters), total))
    if total:
        raise LookupError(f"list {opened.spec.code!r} adds nothing up")
    query = opened.definition.build_query(search=None, filters=dict(filters))
    return [("", reader.count(opened.ctx, query))]


def _text(currency: str, value: object, total: str) -> str:
    return amount_text(currency, value) if total else str(int(str(value)))


def _card(db: Any, opened: Opened, part: Card) -> list[dict[str, Any]] | None:
    with figure_guard(db):
        found = _read(opened, part.label, part.filters, part.total)
    if found is None:
        return None
    href = list_address(opened, part.filters)
    return [
        {"value": _text(currency, value, part.total), "href": href}
        for currency, value in found
    ]


def _bars(db: Any, opened: Opened, part: Bars) -> list[BarView] | None:
    spec = next((f for f in opened.spec.filters if f.key == part.by), None)
    if (
        spec is None
        or spec.options is None
        or part.by not in opened.definition.filterable_keys
    ):
        return None
    if callable(spec.options):
        options = action_field_options(opened.ctx, spec)  # type: ignore[arg-type]
    else:
        options = tuple((v, opened.label(t)) for v, t in spec.options)
    bars: list[BarView] = []
    with figure_guard(db):
        for value, name in options[:_MOST_BARS]:
            filters = {**part.filters, part.by: value}
            found = _read(opened, part.label, filters, part.total)
            if found is None:
                return None
            href = list_address(opened, filters)
            bars.extend(
                BarView(
                    name,
                    Decimal(str(number)),
                    _text(currency, number, part.total),
                    href,
                    currency,
                )
                for currency, number in found
            )
    return sorted(bars, key=lambda bar: bar.group)


def _series(
    request: Request,
    db: Any,
    opened: Opened,
    part: Series,
    words: Mapping[str, str],
    tenant_id: Any,
) -> dict[str, Any] | None:
    reader: Any = opened.spec.reader
    if not hasattr(reader, "series"):
        raise LookupError(f"list {opened.spec.code!r} has no dates to count over")
    end = _day(request.query_params.get("to")) or company_day(
        db, tenant_id, datetime.now(UTC)
    )
    start = _day(request.query_params.get("from")) or end - timedelta(part.span - 1)
    if start > end or (end - start).days > 1100:
        start = end - timedelta(part.span - 1)
    query = opened.definition.build_query(search=None, filters=dict(part.filters))
    with figure_guard(db):
        found = reader.series(
            opened.ctx, query, part.over, part.per, part.total, start, end
        )
    currencies = sorted({code for _, code, _ in found}) or [""]
    held = {(day, code): value for day, code, value in found}
    href = list_address(opened, part.filters)
    empty = None if part.unknown else 0
    bars = []
    for code in currencies:
        for day in periods(start, end, part.per):
            value = held.get((day, code), empty)
            text = words["unknown"] if value is None else _text(code, value, part.total)
            number = Decimal(str(value or 0))
            bars.append(BarView(day.isoformat(), number, text, href, code))
    return {"bars": bars, "from": start.isoformat(), "to": end.isoformat()}


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        return None


def _latest(request: Request, db: Any, opened: Opened, part: Latest) -> dict[str, Any]:
    columns = table_columns(opened.columns(), opened.catalogue)[:3]
    query = opened.definition.build_query(search=None, filters=dict(part.filters))
    with figure_guard(db):
        rows = list(opened.spec.reader.page(opened.ctx, query))[: part.rows]
    display = get_request_display(request, db)
    view = rows_view(rows, columns, display)
    data = {
        "columns": columns,
        "rows": view,
        "href": list_address(opened, part.filters),
    }
    item = resource_of(opened.spec.code) if part.actions else None
    if item is not None:
        acts = row_actions(
            opened, opened.ctx, item, rows, request.url.path, only=part.actions
        )
        if acts:
            data["rel"] = {
                "key": part.key,
                "heads": [column["label"] for column in columns],
                "rows": [row.cells for row in view],
                "acts": acts,
            }
    return data


def _block(
    request: Request,
    db: Any,
    tenant: Any,
    party: Any,
    part: Any,
    words: Mapping[str, str],
) -> dict[str, Any] | None:
    opened = open_list(request, db, tenant, party, part.list_code)
    if opened is None:
        return None
    named = dict(part.filters)
    if named and not _usable(opened, named):
        return None
    block: dict[str, Any] = {"key": part.key, "kind": type(part).__name__.lower()}
    try:
        if isinstance(part, Card):
            data: Any = _card(db, opened, part)
        elif isinstance(part, Bars):
            data = _bars(db, opened, part)
        elif isinstance(part, Series):
            data = _series(request, db, opened, part, words, tenant.id)
        else:
            data = _latest(request, db, opened, part)
    except Exception:  # isolated on purpose: one block never stops the others
        _log.warning("dashboard block %s unavailable", part.key, exc_info=True)
        return {**block, "failed": True}
    return None if data is None else {**block, "data": data}


def _chosen(
    request: Request, db: Any, tenant: Any, party: Any, page: Dashboard, holds: Any
) -> list[str]:
    """The person's blocks in their order, else every declared one."""
    registry = request.app.state.wording_registry
    if page.code not in registry.catalogue_map():
        return [part.key for part in page.parts]
    effective = load_effective_columns(
        db,
        registry,
        page.code,
        tenant_id=tenant.id,
        person_id=party.id,
        can_see=holds,
    )
    return [column.key for column in effective.columns]


def get(
    request: Request,
    page: Dashboard,
    db: Any,
    tenant: Any,
    party: Any,
    said: str = "",
) -> Response:
    who = asking(request, db, tenant, party, page)
    if who is None:
        return not_available()
    placeable = getattr(request.app.state, "gathered_parts", {})
    parts = {part.key: part for part in page.parts} | placeable.get(page.code, {})
    chosen = _chosen(request, db, tenant, party, page, who.holds)
    blocks = []
    for key in (k for k in chosen if k in parts):
        part = parts[key]
        if isinstance(part, Measured):
            data = measured_parts.block(request, db, tenant, party, part, who.holds)
            block = data and {"key": key, "kind": "measured", "data": data}
        else:
            block = _block(request, db, tenant, party, part, who.words)
        if block is not None:
            blocks.append({**block, "label": who.label(parts[key].label)})
    # Offered to choose: only blocks whose list this person may open.
    offered = [
        {"key": p.key, "label": who.label(p.label), "on": p.key in chosen}
        for p in parts.values()
        if open_list(request, db, tenant, party, p.list_code) is not None
    ]
    return private(
        render(
            request,
            "staff_workspace/dashboard.html",
            {
                "title": who.label(page.title),
                "blocks": blocks,
                "offered": offered,
                "words": who.words,
                "address": who.path,
                "said": who.words.get(said, ""),
            },
        )
    )


def post(
    request: Request, page: Dashboard, db: Any, tenant: Any, party: Any, form: Any
) -> Response:
    """Save which blocks this person sees."""
    who = asking(request, db, tenant, party, page)
    registry = getattr(request.app.state, "wording_registry", None)
    if who is None or page.code not in registry.catalogue_map():
        return not_available()
    keys = [k for k in form.getlist("block") if isinstance(k, str)]
    if not form.get("reset") and not keys:
        return get(request, page, db, tenant, party, said="choose_one")
    try:
        # The person is the signed-in one, from the session; never a form value.
        save_personal_columns(
            db,
            registry,
            page.code,
            tenant_id=tenant.id,
            person_id=party.id,
            choice={} if form.get("reset") else {"columns": keys},
        )
    except WordingError:
        return get(request, page, db, tenant, party, said="choose_one")
    return redirect(who.path)
