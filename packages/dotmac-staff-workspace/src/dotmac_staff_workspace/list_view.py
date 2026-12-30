"""Turns a list declaration and its rows into what the shared parts draw.

Pure: no request, no database. A reader's row is a mapping with an ``id`` and a
value per column key. How a value is drawn follows the column's kind:

* ``record_link``: ``{"label", "href"}``, or a plain label with the row's ``href``;
* ``status``: ``{"label", "tone"}`` or a plain label;
* ``text``, ``number``, ``money``: shown as text; ``date``: shown as a date.

An address is drawn only when it is a path on this site (one leading slash), so a
reader cannot put a script address in a link.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any, Final

from dotmac_kernel.lists import (
    ActionSpec,
    ListContext,
    ListSpec,
    Rights,
    SearchedOptions,
    action_field_options,
    filter_options,
)
from dotmac_kernel.web_deps import safe_next_url
from dotmac_kernel.wording import ColumnCatalogueSpec, EffectiveColumns
from dotmac_ui.filters import (
    MAX_PRIMARY_CONTROLS,
    ControlKind,
    FilterControl,
    FilterFormDefinition,
    FilterFormView,
    FilterOption,
)
from dotmac_ui.lists import ListDefinition, ListQuery
from dotmac_ui.tables import Tab

__all__ = [
    "CellView",
    "RowView",
    "action_views",
    "filter_definition",
    "table_columns",
    "tabs_for",
    "tab_is_active",
    "rows_view",
    "record_label",
    "facts_view",
    "with_back",
]


_ALIGN_END: Final[frozenset[str]] = frozenset({"number", "money"})
_TONES: Final[frozenset[str]] = frozenset(
    {"neutral", "positive", "info", "warning", "negative"}
)


@dataclass(frozen=True, slots=True)
class CellView:
    kind: str
    text: str = ""
    href: str = ""
    tone: str = "neutral"
    #: The picture of the staff person the cell names, where there is one.
    picture: str = ""


@dataclass(frozen=True, slots=True)
class RowView:
    id: str
    cells: tuple[CellView, ...]
    label: str
    record: Mapping[str, Any]


def _date_text(value: object, display: Any = None) -> str:
    """A date as the tenant shows dates: its time zone and format (a moment with
    its time, a plain date without)
    (``display`` is the request's ``DisplaySettings``; without one, ISO)."""
    if isinstance(value, datetime):
        if display is not None:
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            return str(
                value.astimezone(display.timezone).strftime(display.datetime_format)
            )
        return value.date().isoformat()
    if isinstance(value, date):
        return (
            value.strftime(display.date_format)
            if display is not None
            else value.isoformat()
        )
    return "" if value is None else str(value)


def cell_for(
    kind: str, value: object, row: Mapping[str, Any], display: Any = None
) -> CellView:
    if kind == "record_link":
        if isinstance(value, Mapping):
            return CellView(
                kind,
                str(value.get("label", "")),
                safe_next_url(value.get("href"), default=""),
            )
        return CellView(
            kind,
            "" if value is None else str(value),
            safe_next_url(row.get("href"), default=""),
        )
    if kind == "status":
        if isinstance(value, Mapping):
            tone = str(value.get("tone", "neutral"))
            return CellView(
                kind,
                str(value.get("label", "")),
                tone=tone if tone in _TONES else "neutral",
            )
        return CellView(kind, "" if value is None else str(value))
    if kind == "date":
        return CellView(kind, _date_text(value, display))
    return CellView(kind, "" if value is None else str(value))


def table_columns(
    effective: EffectiveColumns, catalogue: ColumnCatalogueSpec
) -> list[dict[str, Any]]:
    """The ``columns`` the table macro takes, with each column's kind kept."""
    by_key = {c.key: c for c in catalogue.columns}
    out: list[dict[str, Any]] = []
    for column in effective.columns:
        spec = by_key[column.key]
        out.append(
            {
                "key": column.key,
                "label": column.label,
                "sortable": spec.sortable,
                "align": "end" if spec.kind in _ALIGN_END else "",
                "priority": column.priority,
                "kind": spec.kind,
            }
        )
    return out


def record_label(
    row: Mapping[str, Any], columns: Sequence[Mapping[str, Any]], fallback: str
) -> str:
    """A name for the record in a message: its first shown column's text."""
    for column in columns:
        value = row.get(column["key"])
        if isinstance(value, Mapping):
            value = value.get("label")
        if value not in (None, ""):
            return str(value)
    return fallback


def _named(
    cell: CellView, column: Mapping[str, Any], named: Mapping[str, str]
) -> CellView:
    """The kept name of an optional record, linked to that record's page."""
    href = safe_next_url(named.get(str(column["key"])), default="")
    return replace(cell, href=href) if href and cell.text else cell


def _pictured(cell: CellView, picture: str) -> CellView:
    return replace(cell, picture=picture) if picture else cell


def rows_view(
    rows: Iterable[Mapping[str, Any]],
    columns: Sequence[Mapping[str, Any]],
    display: Any = None,
) -> tuple[RowView, ...]:
    """Rows ready to draw. A row with no ``id`` raises: the page then shows the
    list as failed instead of drawing rows that cannot be acted on."""
    out: list[RowView] = []
    for row in rows:
        ident = str(row["id"])
        named = row.get("_named") or {}
        pictured = row.get("_pictured") or {}
        cells = tuple(
            _pictured(
                _named(
                    cell_for(str(c["kind"]), row.get(c["key"]), row, display), c, named
                ),
                pictured.get(c["key"], ""),
            )
            for c in columns
        )
        out.append(RowView(ident, cells, record_label(row, columns, ident), row))
    return tuple(out)


def with_back(rows: Iterable[RowView], back: str) -> tuple[RowView, ...]:
    """Each record link of each row carries the list as the person left it, so
    Back from the record returns to the same filters and page."""
    from urllib.parse import urlencode

    if not back:
        return tuple(rows)
    out: list[RowView] = []
    for row in rows:
        cells = []
        for cell in row.cells:
            if cell.kind == "record_link" and cell.href and "?" not in cell.href:
                cell = replace(cell, href=f"{cell.href}?{urlencode({'back': back})}")
            cells.append(cell)
        out.append(replace(row, cells=tuple(cells)))
    return tuple(out)


def facts_view(
    row: Mapping[str, Any],
    catalogue: ColumnCatalogueSpec,
    can_see: Callable[[str], bool],
    label: Callable[[Any], str],
    display: Any = None,
) -> list[dict[str, Any]]:
    """The preview's facts: every column the viewer may see, shown or not."""
    facts: list[dict[str, Any]] = []
    for column in catalogue.columns:
        if column.permission is not None and not can_see(column.permission):
            continue
        cell = cell_for(column.kind, row.get(column.key), row, display)
        cell = _named(cell, {"key": column.key}, row.get("_named") or {})
        fact: dict[str, Any] = {"label": label(column.label), "text": cell.text}
        if column.kind == "status" and cell.text:
            fact = {
                "label": fact["label"],
                "badge": {"label": cell.text, "tone": cell.tone},
            }
        elif cell.href:
            fact = {
                "label": fact["label"],
                "link": {"label": cell.text, "href": cell.href, "peek": ""},
            }
        if column.kind == "note":
            fact["full"] = True  # the longest text: a full-width row, first
        facts.append(fact)
    facts.sort(key=lambda f: not f.get("full"))
    return facts


def _with_chosen(
    ctx: ListContext,
    options: SearchedOptions,
    offered: tuple[tuple[str, str], ...],
    chosen: Mapping[str, str] | None,
    key: str,
) -> tuple[tuple[str, str], ...]:
    """A choice the address holds and the drawn ones do not (a later record, or
    several) is drawn too, named: applying the form must keep it."""
    value = (chosen or {}).get(key)
    if not value or value in {v for v, _ in offered}:
        return offered
    names = dict(options.named(ctx, value.split(",")))
    if not names:
        return offered
    return ((value, ", ".join(names.values())), *offered)


def without_search_box(
    spec: ListSpec, ctx: ListContext, view: FilterFormView
) -> FilterFormView:
    """A person with no field to search has no search box. An address that still
    holds words shows them as any filter in use, to be removed."""
    searchable = getattr(spec.reader, "searchable", None)
    if searchable is None or searchable(ctx):
        return view
    return replace(view, fields=tuple(f for f in view.fields if f.kind != "search"))


def filter_definition(
    spec: ListSpec,
    ctx: ListContext,
    definition: ListDefinition,
    label: Callable[[Any], str],
    *,
    search_label: str,
    apply_label: str,
    clear_label: str,
    record_names: Mapping[str, tuple[str, str]] | None = None,
    chosen: Mapping[str, str] | None = None,
    choices_url: Callable[[str], str] | None = None,
) -> FilterFormDefinition:
    """The filter form: search first, then each declared filter."""
    controls = [
        FilterControl(
            "search", search_label, ControlKind.SEARCH, placeholder=search_label
        )
    ]
    offers = [f for f in spec.filters if not f.permission or ctx.can(f.permission)]
    # The row holds a few: the first common ones, in the declared order.
    first = {f.key for f in [f for f in offers if f.common][:MAX_PRIMARY_CONTROLS]}
    for f in offers:
        if f.kind == "choice":
            # A choice offers its values: declared words (renamable) or the list's
            # own function of the person's context.
            if callable(f.options):
                offered = filter_options(ctx, f)
            else:
                offered = tuple((v, label(text)) for v, text in f.options or ())
            search_url = ""
            if isinstance(f.options, SearchedOptions):
                offered = _with_chosen(ctx, f.options, offered, chosen, f.key)
                if choices_url is not None and f.options.more(ctx):
                    search_url = choices_url(f.key)
            offered = tuple((v, t) for v, t in offered if t)
            if not offered:
                # Nothing to choose yet: no filter, unless the address holds a
                # value, which must stay drawn to be taken off.
                held = (chosen or {}).get(f.key)
                if not held:
                    continue
                offered = ((held, held),)
            controls.append(
                FilterControl(
                    f.key,
                    label(f.label),
                    ControlKind.SELECT,
                    options=tuple(FilterOption(v, t) for v, t in offered),
                    primary=f.key in first,
                    search_url=search_url,
                )
            )
        elif f.key in (record_names or {}):
            # a record filter that is set names its record, not its id
            value, name = (record_names or {})[f.key]
            controls.append(
                FilterControl(
                    f.key,
                    label(f.label),
                    ControlKind.SELECT,
                    options=(FilterOption(value, name),),
                    primary=f.key in first,
                )
            )
        else:
            controls.append(
                FilterControl(
                    f.key, label(f.label), ControlKind.TEXT, primary=f.key in first
                )
            )
    return FilterFormDefinition(
        key=definition.key,
        list=definition,
        controls=tuple(controls),
        apply_label=apply_label,
        clear_label=clear_label,
    )


#: Page state that is not a filter and that every link in the list keeps (the view).
KEPT_EXTRAS: frozenset[str] = frozenset({"view", "tab"})


def tab_keys(spec: ListSpec) -> frozenset[str]:
    """The filters the tabs themselves set; every other filter belongs to the
    person and stays when a tab is chosen."""
    return frozenset(k for tab in spec.tabs for k in tab.filters)


def tab_is_active(
    filters: Mapping[str, str], query: ListQuery, keys: frozenset[str] | None = None
) -> bool:
    mine = dict(query.filters)
    if keys is not None:
        mine = {k: v for k, v in mine.items() if k in keys}
    return mine == dict(filters)


def tabs_for(
    spec: ListSpec,
    query: ListQuery,
    definition: ListDefinition,
    base_url: str,
    label: Callable[[Any], str],
    count: Callable[[ListQuery], int | None],
    *,
    count_all: Callable[[ListQuery, list[Mapping[str, str]]], list[int | None] | None]
    | None = None,
    holds: Callable[[str], bool] | None = None,
) -> list[Tab]:
    """One tab per declared tab, each with its true count (``None`` when it could
    not be read: the part says Unavailable, never zero). The current search and
    the person's own filters stay, so a count is what the list would show."""
    keys = tab_keys(spec)
    kept = {k: v for k, v in dict(query.filters).items() if k not in keys}

    def asking(filters: Mapping[str, str]) -> ListQuery:
        return definition.build_query(
            search=query.search,
            filters=dict(filters),
            sort_by=query.sort_by,
            sort_dir=query.sort_dir,
            per_page=query.per_page,
            extras={k: v for k, v in query.extras if k in KEPT_EXTRAS},
        )

    # A tab on a filter the person may not use does not exist for them.
    barred = {
        f.key
        for f in spec.filters
        if holds is not None and f.permission and not holds(f.permission)
    }
    offered = [t for t in spec.tabs if not barred & set(t.filters)]
    targets = [asking({**kept, **dict(tab.filters)}) for tab in offered]
    counts = None
    if count_all is not None and offered:
        counts = count_all(asking(kept), [tab.filters for tab in offered])
    if counts is None:
        counts = [count(target) for target in targets]
    tabs: list[Tab] = []
    for tab, target, total in zip(offered, targets, counts, strict=True):
        active = tab_is_active(tab.filters, query, keys)
        if total == 0 and not tab.always and not active:
            continue
        tabs.append(Tab(label(tab.label), target.url(base_url), total, active))
    # The open tab stays in the row, wherever it was declared.
    return [
        replace(tab, more=place >= spec.tabs_shown and not tab.active)
        for place, tab in enumerate(tabs)
    ]


def _field_options(
    ctx: ListContext | None,
    field: Any,
    label: Callable[[Any], str],
    memo: dict[Any, Any] | None,
) -> list[tuple[str, str]]:
    """A select field's options; a function of the person is read once per page."""
    if not callable(field.options):
        return [(v, label(t)) for v, t in field.options]
    if ctx is None:
        return []
    key = id(field)
    if memo is not None and key in memo:
        return memo[key]
    found = list(action_field_options(ctx, field))
    if memo is not None:
        memo[key] = found
    return found


def action_views(
    spec: ListSpec,
    row: Mapping[str, Any] | None,
    *,
    holds: Callable[[Rights], bool],
    label: Callable[[Any], str],
    url: Callable[[ActionSpec], str],
    bulk_only: bool = False,
    ctx: ListContext | None = None,
    memo: dict[Any, Any] | None = None,
    form_url: Callable[[ActionSpec], str] | None = None,
) -> list[dict[str, Any]]:
    """Actions as the action parts read them. An action with fields and no
    confirmation opens its own form page (``form_url``). ``allowed`` is the permission
    result; ``applies`` is the declared state rule for this record."""
    views: list[dict[str, Any]] = []
    for action in spec.actions:
        if bulk_only and not action.bulk:
            continue
        if not bulk_only and not action.row:
            continue
        if ctx is not None and action.when is not None and not action.when(ctx):
            continue
        offered = row is None or action.drawn_for is None or action.drawn_for(row)
        applies = True if row is None else offered and action.applies(row)
        reason = ""
        if offered and not applies and action.unavailable is not None:
            reason = label(action.unavailable)
        address = url(action)
        page = address
        if form_url is not None and action.fields and not action.confirm:
            page = form_url(action)
        views.append(
            {
                "code": action.code,
                "label": label(action.label),
                "tone": action.tone,
                "allowed": holds(action.permission),
                "applies": applies,
                "reason": reason,
                "confirm": label(action.confirm) if action.confirm else "",
                "url": address,
                "confirm_url": page,
                "page": page != address,
                "bulk": action.bulk,
                "fields": [
                    {
                        "name": f.name,
                        "label": label(f.label),
                        "kind": f.kind,
                        "required": f.required,
                        "options": _field_options(ctx, f, label, memo),
                    }
                    for f in action.fields
                ],
            }
        )
    return views
