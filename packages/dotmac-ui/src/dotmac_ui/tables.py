"""Value shapes and pure helpers for the shared list parts (drawing only).

Nothing here reads a database, a request or a module: a module declares its
columns, tabs and selection by shape (objects or mappings with these names) and
the templates draw them. Column order and visibility are resolved here so the
server sends only what is shown, with the fixed columns kept outside the choice.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

__all__ = [
    "FIXED_KINDS",
    "ColumnChoice",
    "ColumnsPanel",
    "SelectionView",
    "Tab",
    "columns_panel",
    "move_column",
    "columns_target",
    "filter_tabs",
    "resolve_columns",
]

#: Column kinds drawn outside the user's choice: always shown, never reordered.
FIXED_KINDS: Final[frozenset[str]] = frozenset({"selection", "actions"})


def _get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def resolve_columns(
    catalogue: Sequence[Any],
    chosen: Iterable[str] | None = None,
    *,
    default_limit: int | None = None,
) -> list[str]:
    """The keys to draw, in order: fixed ``selection``, the choice, fixed ``actions``.

    ``catalogue`` items have ``key`` and optionally ``default``, ``required`` and
    ``kind``. With no choice the declared defaults show (at most ``default_limit``
    of them when a limit is given; required columns never count against it). A
    choice keeps its order, drops unknown, fixed and repeated keys, and cannot
    hide a required column. A column absent from the catalogue (for example one
    the viewer may not see) is never returned, whatever was chosen. An empty choice, or
    one with nothing but required columns, shows the declared defaults.
    """
    known = {str(_get(c, "key")): c for c in catalogue}
    fixed_first = [k for k, c in known.items() if _get(c, "kind") == "selection"]
    fixed_last = [k for k, c in known.items() if _get(c, "kind") == "actions"]
    free = {k: c for k, c in known.items() if _get(c, "kind") not in FIXED_KINDS}
    required = [k for k, c in free.items() if _get(c, "required", False)]
    chosen = None if chosen is None else list(chosen)
    # No choice, an empty one, or one with only the required columns means the defaults.
    if chosen is None or not any(k in free and k not in required for k in chosen):
        picked = [k for k, c in free.items() if _get(c, "default", False)]
        extras = [k for k in picked if k not in required]
        if default_limit is not None:
            extras = extras[: max(default_limit - len(required), 0)]
        order = [k for k in free if k in required or k in extras]
    else:
        order = []
        for key in chosen:
            if key in free and key not in order:
                order.append(key)
        order = [k for k in required if k not in order] + order
    return fixed_first + order + fixed_last


def move_column(
    order: Sequence[str], key: str, direction: Literal["up", "down"]
) -> list[str]:
    """``order`` with ``key`` moved one place; unchanged at an edge or if absent."""
    items = list(order)
    if key not in items:
        return items
    at = items.index(key)
    to = at - 1 if direction == "up" else at + 1
    if 0 <= to < len(items):
        items[at], items[to] = items[to], items[at]
    return items


@dataclass(frozen=True, slots=True)
class Tab:
    """One tab: a set of filters, its link and its true count (None = unreadable)."""

    label: str
    href: str
    count: int | None = None
    active: bool = False
    #: Sits under "More" beside the row of tabs.
    more: bool = False


@dataclass(frozen=True, slots=True)
class SelectionView:
    """How rows are selected on this page.

    ``mode`` is ``none``, ``page`` (this page ticked) or ``all`` (every matching
    row). The tick boxes belong to the form named ``form_id`` (the bulk bar owns
    it); ``all_href`` and ``clear_href`` are plain links.
    """

    form_id: str
    total: int
    mode: Literal["none", "page", "all"] = "none"
    selected: frozenset[str] = frozenset()
    name: str = "ids"
    all_href: str = ""
    clear_href: str = ""

    def __post_init__(self) -> None:
        if self.mode not in ("none", "page", "all"):
            raise ValueError("selection mode must be none, page or all")
        if self.total < 0:
            raise ValueError("selection total cannot be negative")

    def checked(self, row_id: object) -> bool:
        return self.mode == "all" or str(row_id) in self.selected


@dataclass(frozen=True, slots=True)
class ColumnChoice:
    key: str
    label: str
    visible: bool
    required: bool = False


@dataclass(frozen=True, slots=True)
class ColumnsPanel:
    """The Columns form: choices (shown ones first, in order) and where it posts."""

    action: str
    choices: tuple[ColumnChoice, ...]
    csrf_token: str = ""
    preserved: tuple[tuple[str, str], ...] = field(default=())
    page_sizes: tuple[int, ...] = ()
    page_size: int = 0


def columns_panel(
    catalogue: Sequence[Any],
    shown: Sequence[str],
    *,
    action: str,
    csrf_token: str = "",
    preserved: Iterable[tuple[str, str]] = (),
    page_sizes: Sequence[int] = (),
    page_size: int = 0,
) -> ColumnsPanel:
    """Build the panel: the fixed columns are left out, shown ones lead in order.
    ``page_sizes`` (with the one in force) adds the person's rows per page."""
    free = {
        str(_get(c, "key")): c for c in catalogue if _get(c, "kind") not in FIXED_KINDS
    }
    lead = [k for k in shown if k in free]
    rest = [k for k in free if k not in lead]
    choices = tuple(
        ColumnChoice(
            k,
            str(_get(free[k], "label", k)),
            k in lead,
            bool(_get(free[k], "required", False)),
        )
        for k in lead + rest
    )
    return ColumnsPanel(
        action, choices, csrf_token, tuple(preserved), tuple(page_sizes), page_size
    )


def filter_tabs(
    query: Any,
    base_url: str,
    key: str,
    options: Sequence[tuple[str, str]],
    count: Any,
    *,
    all_label: str,
) -> list[Tab]:
    """Tabs that are one value of the filter ``key`` each, plus an "all" tab.

    ``count(filters)`` is the true number of rows for a filter set; every tab's count
    keeps the other filters and the search in force. Links come from the query, so
    every other piece of list state travels with them.
    """

    filters = dict(query.filters)
    others = {k: v for k, v in filters.items() if k != key}
    tabs = [
        Tab(
            all_label,
            query.with_filters({key: None}).url(base_url),
            count(others),
            key not in filters,
        )
    ]
    for value, label in options:
        tabs.append(
            Tab(
                label,
                query.with_filters({key: value}).url(base_url),
                count({**others, key: value}),
                filters.get(key) == value,
            )
        )
    return tabs


def columns_target(
    base_url: str,
    catalogue: Sequence[Any],
    form: Mapping[str, Sequence[str]],
    *,
    columns_key: str = "columns",
) -> str:
    """Where the Columns panel goes after Save, Reset or a move: the same list, with all
    other state kept and the new choice as one comma-separated parameter."""

    from urllib.parse import urlencode

    control = {"csrf_token", columns_key, "move", "save", "reset"}
    keep = [(k, v) for k, vs in form.items() if k not in control for v in vs]
    free = [
        str(_get(c, "key")) for c in catalogue if _get(c, "kind") not in FIXED_KINDS
    ]
    chosen: list[str] | None = None
    if "reset" not in form:
        order = [
            k
            for k in resolve_columns(catalogue, form.get(columns_key, []))
            if k in free
        ]
        move = (form.get("move") or [""])[0]
        key, _, direction = move.partition(":")
        if key:
            order = move_column(order, key, "up" if direction == "up" else "down")
        chosen = order
    if chosen:
        keep.append((columns_key, ",".join(chosen)))
    return base_url + ("?" + urlencode(keep) if keep else "")
