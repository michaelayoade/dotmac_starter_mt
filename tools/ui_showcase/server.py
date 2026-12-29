# ruff: noqa: E501, S106
"""Local showcase of the shared list parts, with made-up data (never installed).

Run with ``make ui-showcase``. It binds 127.0.0.1 only, serves the compiled
stylesheet and scripts from the dotmac-ui package, and draws each part in each
state: ``/`` lists the pages, ``/list`` is one complete list page, ``/parts``
holds the states. Add ``?theme=dark`` for the dark theme.
"""

from __future__ import annotations

import argparse
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import dotmac_ui
from dotmac_ui.entities import EntityLink
from dotmac_ui.figures import FigureView, SectionView
from dotmac_ui.filters import (
    ControlKind,
    FilterControl,
    FilterFormDefinition,
    FilterOption,
    PreservedValue,
)
from dotmac_ui.lists import (
    ListDefinition,
    ListFieldDefinition,
    PageMeta,
    UnknownListParameter,
)
from dotmac_ui.navigation import NavEntry, Workspace, build_menu
from dotmac_ui.settings_parts import (
    SECTION_MAX_DEFAULT,
    validate_sections,
    visible_groups,
)
from dotmac_ui.tables import (
    SelectionView,
    columns_panel,
    columns_target,
    filter_tabs,
    resolve_columns,
)
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup

HOST = "127.0.0.1"
PORT = 8007
STATIC = Path(dotmac_ui.static_dir())
ENV = Environment(
    loader=FileSystemLoader(str(dotmac_ui.template_dir())),
    autoescape=True,
    undefined=StrictUndefined,
)

LIST = ListDefinition(
    key="people",
    noun="person",
    noun_plural="people",
    fields=(
        ListFieldDefinition("search", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("segment", "Segment", filterable=True),
        ListFieldDefinition("customer", "Customer", filterable=True),
        ListFieldDefinition("created_from", "Created from", filterable=True),
        ListFieldDefinition("created_to", "Created to", filterable=True),
        ListFieldDefinition("name", "Name", sortable=True),
        ListFieldDefinition("account", "Account", sortable=True),
        ListFieldDefinition("created", "Created", sortable=True),
    ),
    default_sort="name",
    default_sort_dir="asc",
    extra_keys=("view", "columns", "select"),
)
FORM = FilterFormDefinition(
    key="people",
    list=LIST,
    controls=(
        FilterControl(
            "search",
            LIST.search_label(),
            ControlKind.SEARCH,
            placeholder=LIST.search_label(),
        ),
        FilterControl(
            "status",
            "Status",
            ControlKind.SELECT,
            options=(
                FilterOption("active", "Active"),
                FilterOption("suspended", "Suspended"),
            ),
        ),
        FilterControl(
            "segment",
            "Segment",
            ControlKind.SELECT,
            options=(FilterOption("home", "Home"), FilterOption("biz", "Business")),
        ),
        FilterControl("created_from", "Created from", ControlKind.DATE),
        FilterControl("created_to", "Created to", ControlKind.DATE),
    ),
    dropped_keys=(),
)
CATALOGUE = [
    {"key": "pick", "label": "", "kind": "selection"},
    {
        "key": "name",
        "label": "Name",
        "required": True,
        "default": True,
        "sortable": True,
    },
    {
        "key": "account",
        "label": "Account",
        "default": True,
        "sortable": True,
        "priority": 2,
    },
    {"key": "status", "label": "Status", "default": True},
    {"key": "segment", "label": "Segment", "default": True, "priority": 3},
    {
        "key": "created",
        "label": "Created",
        "default": True,
        "sortable": True,
        "priority": 3,
    },
    {"key": "notes", "label": "Notes"},
    {"key": "menu", "label": "", "kind": "actions"},
]
NAMES = (
    "Ada Obi", "Bayo Adeyemi", "Chidi Eze", "Dami Lawal", "Efe Okoro", "Funmi Bello",
    "Gbenga Ojo", "Hauwa Musa", "Ife Nwosu", "Jide Kalu",
)  # fmt: skip
ROWS = [
    {
        "id": f"p{i:03d}",
        "name": NAMES[i % 10] + (f" {i // 10 + 1}" if i >= 10 else ""),
        "account": f"A-{1000 + i}",
        "status": ("Active", "positive") if i % 4 else ("Suspended", "warning"),
        "segment": "Home" if i % 3 else "Business",
        "created": f"2026-{1 + i % 12:02d}-{1 + i % 27:02d}",
        "notes": "Made-up note",
    }
    for i in range(60)
]
WORKSPACES = (
    Workspace("h", "Home", "overview", 1),
    Workspace("c", "People", "customers", 2),
    Workspace("e", "Work", "engagement", 3),
    Workspace("s", "Settings", "administration", 4),
)
ENTRIES = (
    NavEntry("home", "Home", "/home", 1),
    NavEntry("people", "People", "/list", 1),
    NavEntry("tickets", "Tickets", "/tickets", 1),
    NavEntry("parts", "Parts", "/parts", 2),
    NavEntry("form", "Long form", "/form", 3),
    NavEntry("settings", "Settings", "/settings", 1),
)
PLACEMENT = {
    "home": "h",
    "people": "c",
    "tickets": "e",
    "parts": "e",
    "form": "e",
    "settings": "s",
}


def menu_for(path: str):
    """The menu with the entry that owns this address marked as the real place."""
    owner = next(
        (e.href for e in ENTRIES if path == e.href or path.startswith(e.href + "/")),
        "/home",
    )
    return build_menu(WORKSPACES, PLACEMENT, ENTRIES, owner)


REFRESH_WORDS = {
    "refreshing": "Updating",
    "refresh_failed": "Could not update, showing the last result",
    "retry": "Retry",
}
MESSAGE_WORDS = {"messages": "Messages", "dismiss": "Dismiss"}
MESSAGES = {
    "saved": {"tone": "positive", "text": "Settings saved"},
    "done": {"tone": "positive", "text": "Bayo Adeyemi suspended"},
    "info": {"tone": "info", "text": "2 accounts queued for review"},
    "error": {
        "tone": "negative",
        "text": "Account A-1000 was not closed: it has open items",
    },
}
FORM_WORDS = {
    "from": "From",
    "to": "To",
    "range_invalid": "The end is before the start",
    "add": "Add row",
    "remove": "Remove",
    "move_up": "Move up",
    "move_down": "Move down",
    "row_added": "Row added",
    "row_removed": "Row removed",
    "row_moved": "Row moved",
    "field": "Field",
    "operator": "Operator",
    "value": "Value",
    "steps": "Steps",
    "done": "Done",
    "current": "Current",
    "upcoming": "Upcoming",
}
WORDS = {
    "cancel": "Cancel",
    "confirm": "Confirm",
    "more": "Row actions",
    "selected": "{count} selected",
    "title": "{action} {target}",
    "target": "{count} {noun}",
}


def _actions_for(row: dict | None = None) -> list[dict]:
    """The made-up action declarations; legality follows the row's state."""
    suspended = row is not None and row["status"][0] == "Suspended"
    return [
        {
            "code": "open",
            "label": "Open",
            "tone": "neutral",
            "allowed": True,
            "url": "/act/open",
        },
        {
            "code": "suspend",
            "label": "Suspend",
            "tone": "warning",
            "allowed": True,
            "applies": not suspended,
            "reason": "Already suspended",
            "confirm": "The person loses access until reopened.",
            "confirm_url": "/confirm/suspend",
            "url": "/act/suspend",
            "bulk": True,
            "fields": [
                {
                    "name": "reason",
                    "label": "Reason",
                    "kind": "textarea",
                    "required": True,
                }
            ],
        },
        {
            "code": "close",
            "label": "Close",
            "tone": "negative",
            "allowed": True,
            "confirm": "The account is closed and cannot be reopened.",
            "confirm_url": "/confirm/close",
            "url": "/act/close",
            "bulk": True,
        },
        {"code": "hidden", "label": "Not permitted", "allowed": False, "url": "/x"},
    ]


def _macro(template: str, name: str):
    return getattr(
        ENV.get_template(f"dotmac_ui/components/{template}.html").module, name
    )


def _cell(col: str, row: dict) -> str:
    badge = _macro("status_badge", "status_badge")
    if col == "name":
        return (
            '<td class="dmui-table__cell dmui-table__cell--title">'
            f"{_macro('entity_link', 'record_link')('/rec/' + row['id'], row['name'], 'person:' + row['id'])}</td>"
        )
    if col == "status":
        return f'<td class="dmui-table__cell">{badge(row["status"][0], row["status"][1])}</td>'
    nowrap = " dmui-table__cell--nowrap" if col in ("account", "created") else ""
    return f'<td class="dmui-table__cell{nowrap}">{row[col]}</td>'


def table_html(
    rows,
    shown,
    *,
    selection=None,
    layout="auto",
    query=None,
    total=60,
    with_menu=False,
    failed=False,
    filtered=False,
    create=True,
):
    columns = [c for c in CATALOGUE if c["key"] in shown and "kind" not in c]
    query = query or LIST.build_query(search=None, filters={})
    if with_menu:
        columns = [*columns, {"key": "menu", "label": "Actions"}]
    menu = _macro("actions", "row_menu")

    def body(row):
        cells = "".join(_cell(c["key"], row) for c in columns if c["key"] != "menu")
        if with_menu:
            cells += (
                '<td class="dmui-table__cell dmui-table__cell--end">'
                + str(
                    menu(
                        _actions_for(row),
                        WORDS,
                        "demo",
                        row["name"],
                        "1 record",
                        row["id"],
                        "row-" + row["id"],
                        "account " + row["account"],
                    )
                )
                + "</td>"
            )
        return Markup(cells)

    html = str(
        _macro("data_table", "data_table")(
            columns,
            rows,
            query=query,
            base_url="/list",
            label="People",
            empty_title="No people yet",
            empty_message="People you add appear here.",
            create_label="Add person" if create else "",
            create_url="/new" if create else "",
            clear_url="/list",
            retry_url="/list",
            failed=failed,
            filtered=filtered,
            row_ids=[r["id"] for r in rows],
            selection=selection,
            layout=layout,
            caller=body,
        )
    )
    return html


def toolbar_html(*, filtered=False, columns=True, switch="auto", search=None):
    filters = {"status": "active", "customer": "c1"} if filtered else {}
    query = LIST.build_query(
        search="ada" if filtered else (search or None), filters=filters
    )
    view = FORM.bind(
        base_url="/list",
        query=query,
        preserved=[PreservedValue("customer", "c1")] if filtered else [],
        preserved_links={"customer": EntityLink("Ada Obi", "/rec/p000", "customer:c1")}
        if filtered
        else None,
    )
    panel = (
        columns_panel(
            CATALOGUE,
            resolve_columns(CATALOGUE),
            action="/list",
            csrf_token="demo",
        )
        if columns
        else None
    )
    sw = (
        {
            "table_href": LIST.build_query(
                search=None, filters={}, extras={"view": "table"}
            ).url("/list"),
            "cards_href": LIST.build_query(
                search=None, filters={}, extras={"view": "cards"}
            ).url("/list"),
            "current": switch,
        }
        if switch
        else None
    )
    range_html = str(
        _macro("filter_advanced", "date_range")(
            "created_from", "created_to", "Created", FORM_WORDS
        )
    )
    cond_html = str(
        _macro("filter_advanced", "condition_rows")(
            "cond",
            [("status", "Status"), ("segment", "Segment")],
            [("is", "is"), ("is_not", "is not")],
            [],
            FORM_WORDS,
        )
    )
    return str(
        _macro("list_toolbar", "list_toolbar")(
            view,
            columns=panel,
            switch=sw,
            live_ms=350,
            caller=lambda: Markup(range_html + cond_html),
        )
    )


def dataset(filtered: bool, search: str = "", status: str = "") -> list[dict]:
    """The rows the list shows: those the sample search, tab and filters keep."""
    rows = ROWS
    if filtered:
        rows = [
            r for r in rows if "ada" in r["name"].lower() and r["status"][0] == "Active"
        ]
    if search:
        rows = [r for r in rows if search.lower() in r["name"].lower()]
    if status:
        rows = [r for r in rows if r["status"][0] == status]
    return rows


TAB_STATUS = {"a": "Active", "s": "Suspended", "c": "Closed"}


def tabs_html(
    search: str = "",
    current: str = "",
    filtered: bool = False,
    unavailable: str = "",
):
    query = LIST.build_query(
        search=search or None,
        filters={"status": TAB_STATUS[current].lower()} if current else {},
    )
    tabs = filter_tabs(
        query,
        "/list",
        "status",
        [(v.lower(), v) for v in TAB_STATUS.values()],
        lambda f: len(dataset(filtered, search, f.get("status", "").title())),
        all_label="All",
    )
    tabs = [
        replace(t, count=None) if t.label == TAB_STATUS.get(unavailable) else t
        for t in tabs
    ]
    return str(_macro("list_tabs", "list_tabs")(tabs))


def pager_html(per_page=25, total=60, search=""):
    query = LIST.build_query(search=search or None, filters={}, per_page=per_page)
    meta = PageMeta.from_query(query, total)
    return str(
        _macro("pagination", "pagination")(
            meta, query, "/list", sizes=(10, 25, 50, 100)
        )
    )


def frame(title: str, inner: str, *, count: str = "", actions: bool = True) -> str:
    page_frame = _macro("page_frame", "page_frame")
    return str(
        page_frame(
            title,
            actions=[{"label": "Add person", "href": "/new", "variant": "primary"}]
            if actions
            else [],
            count=count or None,
            caller=lambda: Markup(inner),
        )
    )


# ---------------------------------------------------------------- tickets (two clicks)
# Made-up tickets. Everything the home figures count is counted from this data with the
# same function the list uses, so a figure and the list it opens can never disagree.
ME = "Demo"
THIS_MONTH, LAST_MONTH = "2026-12", "2026-11"
_STATUSES = {
    "open": ("Open", "info"),
    "pending": ("Pending", "warning"),
    "closed": ("Closed", "neutral"),
}
TICKETS = []
for _i in range(30):
    if _i < 3:
        _state, _who = "open", None
    elif _i < 10:
        _state, _who = "open", ME
    elif _i < 18:
        _state, _who = "pending", NAMES[_i % 10]
    else:
        # Enough of mine for the filtered list to offer a choice of page size.
        _state, _who = "closed", ME if _i < 23 else NAMES[_i % 10]
    TICKETS.append(
        {
            "id": f"T-{100 + _i}",
            "subject": f"Made-up request {_i + 1}",
            "status": _state,
            "assignee": _who,
            "created": f"{THIS_MONTH if _i % 3 else LAST_MONTH}-{1 + _i % 27:02d}",
        }
    )
TLIST = ListDefinition(
    key="tickets",
    noun="ticket",
    noun_plural="tickets",
    fields=(
        ListFieldDefinition("search", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("assignee", "Assignee", filterable=True),
        ListFieldDefinition("month", "Opened", filterable=True),
        ListFieldDefinition("id", "Ticket", sortable=True),
        ListFieldDefinition("subject", "Subject", sortable=True),
        ListFieldDefinition("created", "Created", sortable=True),
    ),
    default_sort="id",
    default_sort_dir="asc",
    extra_keys=("view", "columns", "select"),
)
TFORM = FilterFormDefinition(
    key="tickets",
    list=TLIST,
    controls=(
        FilterControl(
            "search",
            TLIST.search_label(),
            ControlKind.SEARCH,
            placeholder=TLIST.search_label(),
        ),
        FilterControl(
            "status",
            "Status",
            ControlKind.SELECT,
            options=tuple(FilterOption(k, v[0]) for k, v in _STATUSES.items()),
        ),
        FilterControl(
            "assignee",
            "Assignee",
            ControlKind.SELECT,
            options=(FilterOption("none", "Unassigned"), FilterOption("me", "Mine")),
        ),
        FilterControl(
            "month",
            "Opened",
            ControlKind.SELECT,
            options=(
                FilterOption("this", "This month"),
                FilterOption("last", "Last month"),
            ),
        ),
    ),
    dropped_keys=(),
)
TCOLUMNS = [
    {"key": "id", "label": "Ticket", "sortable": True, "required": True},
    {
        "key": "subject",
        "label": "Subject",
        "sortable": True,
        "default": True,
        "priority": 2,
    },
    {"key": "status", "label": "Status", "default": True},
    {"key": "assignee", "label": "Assignee", "default": True, "priority": 3},
    {
        "key": "created",
        "label": "Created",
        "sortable": True,
        "default": True,
        "priority": 3,
    },
]


def ticket_rows(filters: dict, search: str = "") -> list[dict]:
    """The tickets the filters keep. One function for the list and for every figure."""
    out = TICKETS
    if filters.get("status"):
        out = [t for t in out if t["status"] == filters["status"]]
    who = filters.get("assignee")
    if who == "none":
        out = [t for t in out if t["assignee"] is None]
    elif who == "me":
        out = [t for t in out if t["assignee"] == ME]
    month = {"this": THIS_MONTH, "last": LAST_MONTH}.get(filters.get("month", ""))
    if month:
        out = [t for t in out if t["created"].startswith(month)]
    if search:
        needle = search.lower()
        out = [
            t
            for t in out
            if needle in t["subject"].lower() or needle in t["id"].lower()
        ]
    return out


def _int(params, key, default):
    try:
        return int(params.get(key, [default])[0])
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- the one list engine
# Both showcase lists (people, tickets) are drawn by this one function from a spec, and every
# link on the page (tabs, sort heads, pages, rows per page, table/cards, selection, filter
# form, columns panel) is built from the one ListQuery, so no control can drop another's state.
from collections.abc import Callable  # noqa: E402
from dataclasses import dataclass, replace  # noqa: E402


@dataclass(frozen=True)
class ListSpec:
    base_url: str
    title: str
    definition: ListDefinition
    form: FilterFormDefinition
    rows: Callable[[dict, str], list]
    sort_value: Callable[[dict, str], object]
    catalogue: list
    cell: Callable[[str, dict], str]
    tab_key: str
    tabs: tuple
    peek_kind: str
    menu: bool = False
    selectable: bool = False
    create: bool = False


def people_rows(filters: dict, search: str = "") -> list[dict]:
    out = ROWS
    if filters.get("status"):
        want = filters["status"].title()
        out = [r for r in out if r["status"][0] == want]
    if filters.get("segment"):
        want = {"home": "Home", "biz": "Business"}.get(filters["segment"], "")
        out = [r for r in out if r["segment"] == want]
    if filters.get("created_from"):
        out = [r for r in out if r["created"] >= filters["created_from"]]
    if filters.get("created_to"):
        out = [r for r in out if r["created"] <= filters["created_to"]]
    if search:
        out = [r for r in out if search.lower() in r["name"].lower()]
    return out


def _people_cell(key: str, row: dict) -> str:
    return _cell(key, row)


def _ticket_cell(key: str, row: dict) -> str:
    badge = _macro("status_badge", "status_badge")
    if key == "id":
        link = _macro("entity_link", "record_link")(
            f"/tickets/{row['id']}", row["id"], f"ticket:{row['id']}"
        )
        return f'<td class="dmui-table__cell dmui-table__cell--title dmui-table__cell--nowrap">{link}</td>'
    if key == "status":
        label, tone = _STATUSES[row["status"]]
        return f'<td class="dmui-table__cell">{badge(label, tone)}</td>'
    if key == "assignee":
        return f'<td class="dmui-table__cell">{row["assignee"] or "Unassigned"}</td>'
    nowrap = " dmui-table__cell--nowrap" if key == "created" else ""
    return f'<td class="dmui-table__cell{nowrap}">{row[key]}</td>'


def _people_sort(row: dict, key: str):
    return row[key]


def _ticket_sort(row: dict, key: str):
    return row[key]


STRICT = os.environ.get("UI_SHOWCASE_STRICT") == "1"  # test mode
PAGE_PARAMS = ("msg", "failed", "theme")  # page state that is not list state


def list_query(spec: ListSpec, params: dict[str, list[str]]):
    return spec.definition.query_from_request(params, strict=STRICT, ignore=PAGE_PARAMS)


def render_list(spec: ListSpec, params: dict[str, list[str]]) -> str:
    query = list_query(spec, params)
    filters = dict(query.filters)
    search = query.search or ""
    found = spec.rows(filters, search)
    shown_rows, meta = query.page_of(found, spec.sort_value)
    base = spec.base_url

    tabs = filter_tabs(
        query,
        base,
        spec.tab_key,
        spec.tabs,
        lambda f: len(spec.rows(f, search)),
        all_label="All",
    )

    chosen = query.extra_value("columns")
    keys = resolve_columns(spec.catalogue, chosen.split(",") if chosen else None)
    by_key = {c["key"]: c for c in spec.catalogue}
    columns = [by_key[k] for k in keys if "kind" not in by_key[k]]
    if spec.menu:
        columns = [*columns, {"key": "menu", "label": "Actions"}]

    layout = query.extra_value("view")
    layout = layout if layout in ("table", "cards") else "auto"
    select = query.extra_value("select")
    selection = None
    banner = ""
    if spec.selectable:
        selection = SelectionView(
            form_id="bulk",
            total=len(found),
            mode=select if select in ("page", "all") else "none",
            all_href=query.with_extras({"select": "all"}).url(base),
            clear_href=query.with_extras({"select": None}).url(base),
        )
        banner = str(
            _macro("data_table", "selection_banner")(selection, len(shown_rows))
        )

    # A declared filter with no control (a scope such as one customer) travels, never drops.
    scope = {k: v for k, v in query.filters if k not in spec.form.control_keys}
    view = spec.form.bind(base_url=base, query=query, preserved=scope)
    panel = columns_panel(
        spec.catalogue,
        keys,
        action=base,
        csrf_token="demo",
        preserved=[(k, v) for k, v in query.params() if k != "columns"],
    )
    switch = {
        "table_href": query.with_extras({"view": "table"}).url(base),
        "cards_href": query.with_extras({"view": "cards"}).url(base),
        "current": layout,
    }
    toolbar = str(
        _macro("list_toolbar", "list_toolbar")(
            view, columns=panel, switch=switch, live_ms=350
        )
    )

    menu = _macro("actions", "row_menu")

    def body(row):
        cells = "".join(spec.cell(c["key"], row) for c in columns if c["key"] != "menu")
        if spec.menu:
            cells += (
                '<td class="dmui-table__cell dmui-table__cell--end">'
                + str(
                    menu(
                        _actions_for(row),
                        WORDS,
                        "demo",
                        row["name"],
                        "1 record",
                        row["id"],
                        "row-" + row["id"],
                        "account " + row["account"],
                    )
                )
                + "</td>"
            )
        return Markup(cells)

    failed = "failed" in params
    table = str(
        _macro("data_table", "data_table")(
            columns,
            [] if failed else shown_rows,
            query=query,
            base_url=base,
            label=spec.title,
            empty_title=f"No {spec.definition.noun_plural} yet",
            empty_message="",
            create_label="Add person" if spec.create else "",
            create_url="/new" if spec.create else "",
            clear_url=base,
            retry_url=base,
            failed=failed,
            filtered=bool(query.filters or query.search),
            row_ids=[r["id"] for r in shown_rows],
            selection=selection,
            layout=layout,
            caller=body,
        )
    )
    pager = str(
        _macro("pagination", "pagination")(meta, query, base, sizes=(10, 25, 50, 100))
    )
    bulk = ""
    if spec.selectable:
        bulk = str(
            _macro("actions", "bulk_bar")(
                _actions_for(),
                WORDS,
                "demo",
                "bulk",
                "/bulk/preview",
                f"{len(shown_rows)} selected"
                if selection.mode != "none"
                else "0 selected",
                "account",
                "accounts",
                len(shown_rows) if selection.mode != "none" else 0,
            )
        )
        if selection.mode == "none":
            bulk = bulk.replace("data-bulk-bar", "data-bulk-bar hidden", 1)
    part = _macro("list_refresh", "list_part")
    inner = str(
        _macro("list_refresh", "list_refresh")(
            spec.definition.key + "-list",
            REFRESH_WORDS,
            300,
            base,
            caller=lambda: Markup(
                str(
                    part(
                        "tabs",
                        caller=lambda: Markup(
                            str(_macro("list_tabs", "list_tabs")(tabs))
                        ),
                    )
                )
                + toolbar
                + str(part("table", caller=lambda: Markup(banner + table)))
                + str(part("pager", caller=lambda: Markup(pager)))
                + bulk
            ),
        )
    )
    messages = []
    code = params.get("msg", [""])[0]
    if code in MESSAGES:
        messages = [MESSAGES[code]]
    return shell(
        frame(spec.title, inner, actions=spec.create), messages=messages, path=base
    )


PEOPLE = ListSpec(
    base_url="/list",
    title="People",
    definition=LIST,
    form=FORM,
    rows=people_rows,
    sort_value=_people_sort,
    catalogue=CATALOGUE,
    cell=_people_cell,
    tab_key="status",
    tabs=(("active", "Active"), ("suspended", "Suspended"), ("closed", "Closed")),
    peek_kind="person",
    menu=True,
    selectable=True,
    create=True,
)
TICKET_SPEC = ListSpec(
    base_url="/tickets",
    title="Tickets",
    definition=TLIST,
    form=TFORM,
    rows=ticket_rows,
    sort_value=_ticket_sort,
    catalogue=TCOLUMNS,
    cell=_ticket_cell,
    tab_key="status",
    tabs=tuple((k, v[0]) for k, v in _STATUSES.items()),
    peek_kind="ticket",
)


def list_page(params: dict[str, list[str]]) -> str:
    return render_list(PEOPLE, params)


def tickets_page(params: dict[str, list[str]]) -> str:
    return render_list(TICKET_SPEC, params)


def ticket_peek(ticket_id: str) -> str | None:
    """The Quick View body for one ticket, or None when there is no such ticket."""
    from dotmac_ui.entities import EntityRef
    from dotmac_ui.previews import Fact, RecordPreview
    from dotmac_ui.values import StateValue, StatusView

    found = next((t for t in TICKETS if t["id"] == ticket_id), None)
    if found is None:
        return None
    label, tone = _STATUSES[found["status"]]
    preview = RecordPreview(
        ref=EntityRef("ticket", found["id"], f"{found['id']} {found['subject']}"),
        status=StatusView(label, tone),
        facts=(
            Fact("Assignee", StateValue.present(found["assignee"] or "Unassigned")),
            Fact("Created", StateValue.present(found["created"])),
        ),
    )
    return str(
        _macro("quick_view", "quick_view_body")(preview, f"/tickets/{found['id']}", {})
    )


def person_peek(person_id: str) -> str | None:
    from dotmac_ui.entities import EntityRef
    from dotmac_ui.previews import Fact, RecordPreview
    from dotmac_ui.values import StateValue, StatusView

    found = next((r for r in ROWS if r["id"] == person_id), None)
    if found is None:
        return None
    preview = RecordPreview(
        ref=EntityRef("person", found["id"], found["name"]),
        status=StatusView(*found["status"]),
        facts=(
            Fact("Account", StateValue.present(found["account"])),
            Fact("Segment", StateValue.present(found["segment"])),
            Fact("Created", StateValue.present(found["created"])),
        ),
    )
    return str(
        _macro("quick_view", "quick_view_body")(preview, "/rec/" + found["id"], {})
    )


def ticket_page(ticket_id: str) -> str | None:
    found = next((t for t in TICKETS if t["id"] == ticket_id), None)
    if found is None:
        return None
    return shell(
        frame(f"{found['id']} {found['subject']}", "", actions=False),
        path="/tickets",
    )


# ---------------------------------------------------------------- settings at scale
# Keys and labels only (no values) from the settings register: 787 settings in 26 groups.
_NUMBER_ENDS = (
    "_seconds",
    "_minutes",
    "_hours",
    "_days",
    "_sec",
    "_ms",
    "_count",
    "_limit",
    "_max",
    "_min",
    "_pct",
    "_percent",
    "_port",
    "_size",
    "_dbm",
    "_ttl",
    "_start",
    "_padding",
    "_length",
    "_attempts",
    "_retries",
    "_threshold",
    "_timeout",
    "_window",
    "_ratio",
    "_rate",
    "_months",
    "_amount",
    "_amounts",
    "_interval",
)
_CHOICE_ENDS = (
    "_mode",
    "_type",
    "_status",
    "_provider",
    "_method",
    "_policy",
    "_level",
    "_channel",
    "_source",
    "_kind",
    "_algorithm",
    "_position",
    "_samesite",
    "_priority",
)
_LONG_ENDS = (
    "_body",
    "_instructions",
    "_intro",
    "_message",
    "_notice",
    "_accounts",
    "_description",
    "_help_text",
    "_recipients",
    "_resources",
    "_columns",
)


def _kind(key: str) -> str:
    """What the made-up setting is, from its name (a real module declares this)."""
    if key.endswith(("_enabled", "_enforced", "_dry_run", "_active")) or "_use_" in key:
        return "switch"
    if key.endswith(("_color", "_colour")):
        return "colour"
    if key.endswith(_LONG_ENDS):
        return "longtext"
    if key.endswith(_CHOICE_ENDS):
        return "choice"
    if key.endswith(_NUMBER_ENDS):
        return "number"
    return "text"


def _hub_rows() -> list[dict]:
    import json

    here = Path(__file__).parent
    rows = json.loads((here / "settings_sample.json").read_text())
    rules = json.loads((here / "settings_sections.json").read_text())
    for r in rows:
        r["kind"] = _kind(r["key"])
        # Sections by the meaning of the key: the first rule whose words it contains.
        r["section"] = "all"
        for sid, _label, words in rules.get(r["group"], ()):
            if any(w in r["key"] for w in words):
                r["section"] = sid
                break
    return rows


HUB = _hub_rows()


def _hub_groups() -> list[dict]:
    import json

    rules = json.loads((Path(__file__).parent / "settings_sections.json").read_text())
    out = []
    for gid in dict.fromkeys(r["group"] for r in HUB):
        used = {r["section"] for r in HUB if r["group"] == gid}
        declared = [
            {"id": sid, "label": label}
            for sid, label, _w in rules.get(gid, ())
            if sid in used
        ] or [{"id": "all", "label": _words(gid)}]
        out.append({"id": gid, "label": _words(gid), "sections": declared})
    return out


def _words(key: str) -> str:
    return key.replace("_", " ").title()


def _flag(key: str) -> str:
    """Made-up state: a few settings changed, a few need attention (deterministic)."""
    import zlib

    n = zlib.crc32(key.encode())
    if n % 41 == 0:
        return "attention"
    return "changed" if n % 17 == 0 else ""


HUB_GROUPS = _hub_groups()
validate_sections(HUB_GROUPS, HUB)  # a section above the maximum stops the showcase
HUB_PER_PAGE = SECTION_MAX_DEFAULT
HUB_LIST = ListDefinition(
    key="settings",
    fields=(
        ListFieldDefinition("q", "Search", filterable=True),
        ListFieldDefinition("g", "Group", filterable=True),
        ListFieldDefinition("s", "Section", filterable=True),
        ListFieldDefinition("show", "Show", filterable=True),
        ListFieldDefinition("order", "Order", sortable=True),
    ),
    default_sort="order",
    default_sort_dir="asc",
    default_per_page=HUB_PER_PAGE,
    per_page_options=(HUB_PER_PAGE,),
)
HUB_URL = "/settings/hub"


def _default_for(r: dict) -> str:
    """The made-up default of a setting: numbers have one, free text does not."""
    import zlib

    if r["kind"] != "number":
        return ""
    return str(1 + zlib.crc32(r["key"].encode()) % 90)


def _hub_field(r: dict) -> str:
    name = "s-" + r["key"]
    label = r["label"]
    kind = r["kind"]
    if kind == "switch":
        return str(_macro("settings_parts", "switch_field")(name, label, True))
    if kind == "colour":
        return str(
            _macro("settings_parts", "color_field")(
                name, label, "#2563eb", words=SETTINGS_WORDS
            )
        )
    if kind == "choice":
        return str(
            _macro("settings_parts", "choice_field")(
                name,
                label,
                [("a", "Automatic"), ("b", "Manual"), ("c", "Off")],
                "a",
            )
        )
    hint = _default_for(r)
    placeholder = (
        SETTINGS_WORDS["default_value"].format(value=hint)
        if hint
        else SETTINGS_WORDS["not_set"]
    )
    if kind == "longtext":
        return str(
            _macro("form_fields", "textarea_field")(
                name, label, rows=2, placeholder=placeholder
            )
        )
    return str(
        _macro("form_fields", "text_field")(
            name,
            label,
            kind="number" if kind == "number" else "text",
            placeholder=placeholder,
        )
    )


def hub_page(params: dict[str, list[str]]) -> str:
    raw = {k: v for k, v in params.items() if k != "msg"}
    if "q" in raw:
        raw["q"] = [raw["q"][0].strip()[:100]]
    query = HUB_LIST.query_from_request(raw, strict=STRICT, ignore=("msg",))
    q = query.filter_value("q") or ""
    show = query.filter_value("show") or ""
    show = show if show in ("changed", "attention") else ""
    group = query.filter_value("g") or ""
    gids = [g["id"] for g in HUB_GROUPS]
    # Search and the Changed / Needs attention filters look across every group unless one is named.
    if group != "*" and group not in gids:
        group = gids[0] if not (q or show) else "*"
    section = query.filter_value("s") or ""
    labels = {g["id"]: g for g in HUB_GROUPS}
    if group in labels:
        known = [x["id"] for x in labels[group]["sections"]]
        if section not in known:
            section = known[0] if not (q or show) else ""
    else:
        section = ""

    def match(r: dict) -> bool:
        if q and not (q.lower() in r["label"].lower() or q.lower() in r["key"].lower()):
            return False
        return True

    flag = {r["key"]: _flag(r["key"]) for r in HUB}
    in_scope = [
        r
        for r in HUB
        if match(r)
        and (group == "*" or r["group"] == group)
        and (not section or r["section"] == section)
    ]
    pool = [r for r in in_scope if not show or flag[r["key"]] == show]

    def link(**over: object) -> str:
        wanted = {"q": q, "g": group, "s": section, "show": show, **over}
        return HUB_LIST.build_query(
            search=None,
            filters={k: (v or None) for k, v in wanted.items()},
        ).url(HUB_URL)

    def counted(r: dict) -> bool:
        return bool(show) and flag[r["key"]] == show

    # the menu: groups, then their sections; with a filter on, each shows how many match
    menu_groups = [
        {
            "label": _words("everywhere"),
            "count": sum(1 for r in HUB if match(r) and (not show or counted(r)))
            if (q or show)
            else None,
            "pages": [
                {
                    "label": "All groups",
                    "href": link(g="*", s=""),
                    "active": group == "*",
                    "allowed": True,
                }
            ],
        }
    ]
    for g in HUB_GROUPS:
        rows_g = [r for r in HUB if r["group"] == g["id"] and match(r)]
        pages = []
        for sec in g["sections"]:
            n = sum(
                1
                for r in rows_g
                if r["section"] == sec["id"] and (not show or counted(r))
            )
            if (q or show) and n == 0:
                continue
            pages.append(
                {
                    "label": sec["label"],
                    "href": link(g=g["id"], s=sec["id"]),
                    "active": g["id"] == group and sec["id"] == section,
                    "allowed": True,
                    "count": n if (q or show) else None,
                }
            )
        if pages:
            menu_groups.append(
                {
                    "label": g["label"],
                    "count": sum(p["count"] for p in pages) if (q or show) else None,
                    "pages": pages,
                }
            )
    nav = visible_groups(menu_groups)
    if group in labels and section:
        sec_label = next(
            x["label"] for x in labels[group]["sections"] if x["id"] == section
        )
        current = labels[group]["label"] + " / " + sec_label
    elif group in labels:
        current = labels[group]["label"]
    else:
        current = "All groups"
    changed_n = sum(1 for r in in_scope if flag[r["key"]] == "changed")
    attention_n = sum(1 for r in in_scope if flag[r["key"]] == "attention")
    filters = [
        {
            "label": "All",
            "href": link(show=""),
            "active": not show,
            "count": len(in_scope),
        },
        {
            "label": "Changed",
            "href": link(show="changed"),
            "active": show == "changed",
            "count": changed_n,
        },
        {
            "label": "Needs attention",
            "href": link(show="attention"),
            "active": show == "attention",
            "count": attention_n,
        },
    ]
    # more than one page of rows (all groups, a whole group, a long search): a pager
    paged = HUB_LIST.build_query(
        search=None,
        filters={
            "q": q or None,
            "g": group,
            "s": section or None,
            "show": show or None,
        },
        page=int(query.page),
    )
    shown, meta = paged.page_of(pool, lambda r, k: 0)
    notes = _macro("settings_parts", "field_notes")
    item = _macro("settings_parts", "settings_item")
    places = {
        (g["id"], sec["id"]): (g["label"], sec["label"])
        for g in HUB_GROUPS
        for sec in g["sections"]
    }
    parts = []
    for r in shown:
        state = flag[r["key"]]
        where = places[(r["group"], r["section"])]
        located = group == "*" or bool(q) or not section
        extra = str(
            notes(
                ("Changed" if state == "changed" else "Needs attention")
                if state
                else None,
                "info" if state == "changed" else "warning",
                None,
                None,
                None,
                f"{where[0]} \u203a {where[1]}" if located else None,
                link(g=r["group"], s=r["section"], q="", show="") if located else None,
            )
        )
        parts.append(
            str(
                item(
                    r["key"],
                    r["kind"],
                    caller=lambda r=r, extra=extra: Markup(_hub_field(r) + extra),
                )
            )
        )
    pager = ""
    if meta.total_pages > 1:
        pager = str(_macro("pagination", "pagination")(meta, paged, HUB_URL, sizes=()))
    form = (
        f'<form class="dmui-form" method="post" action="{HUB_URL}" data-unsaved-guard>'
        + "".join(parts)
        + str(_macro("form_fields", "form_actions")("Save", sticky=True))
        + "</form>"
        + pager
    )
    inner = str(
        _macro("settings_parts", "settings_frame")(
            nav,
            HUB_URL,
            q,
            filters,
            SETTINGS_WORDS,
            current=current,
            caller=lambda: Markup(form),
        )
    )
    messages = [MESSAGES["saved"]] if params.get("msg") == ["saved"] else []
    return shell(
        frame("Settings", inner, actions=False), messages=messages, path="/settings"
    )


def shell(
    body: str, brand: dict | None = None, messages=(), path: str = "/home"
) -> str:
    shell_frame = _macro("shell_parts", "shell_frame")
    dialog = str(_macro("quick_view", "quick_view_dialog")("/peek/{kind}/{id}"))
    return dialog + str(
        shell_frame(
            menu_for(path),
            "/search",
            brand_name="Showcase",
            brand=brand,
            user_name="Demo",
            sign_out_url="/out",
            csrf_token="demo",
            messages=messages,
            message_words=MESSAGE_WORDS,
            leave_ms=6000,
            caller=lambda: Markup(body),
        )
    )


LOGO = (
    "data:image/svg+xml;utf8,"
    "<svg xmlns='http://www.w3.org/2000/svg' width='120' height='24' viewBox='0 0 120 24'>"
    "<rect width='24' height='24' rx='5' fill='%23ffffff'/>"
    "<text x='32' y='18' font-size='16' font-family='sans-serif' fill='%23ffffff'>Made-up</text></svg>"
)


def _svg(width: int, height: int, fill: str) -> str:
    return (
        "data:image/svg+xml;utf8,"
        f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' "
        f"viewBox='0 0 {width} {height}'><rect width='{width}' height='{height}' "
        f"fill='%23{fill}'/></svg>"
    )


LOGO_SHAPES = (
    ("Normal", 120, 24),
    ("Very wide", 1000, 10),
    ("Very tall", 10, 1000),
    ("Tiny", 8, 8),
)


def logo_samples() -> str:
    """Brand marks by shape and place; light and dark come from the theme switch."""
    mark = _macro("brand_mark", "brand_mark")
    rows = []
    for place in ("shell", "signin"):
        for label, w, h in LOGO_SHAPES:
            brand = {
                "name": "Made-up",
                "logo_url": _svg(w, h, "2563eb"),
                "logo_dark_url": _svg(w, h, "f8fafc"),
            }
            rows.append(
                f'<div class="logo-sample"><span class="logo-sample__label">{place}, {label}</span>'
                f'<span class="logo-sample__dark">{mark(brand, place)}</span></div>'
            )
    return '<div class="logo-samples">' + "".join(rows) + "</div>"


SETTINGS_WORDS = {
    "search": "Search settings",
    "search_submit": "Search",
    "groups": "Settings groups",
    "filters": "Show",
    "advanced": "Advanced",
    "remove": "Remove",
    "choose": "Choose file",
    "not_set": "Not set",
    "default_value": "Default: {value}",
    "replace": "Replace",
    "none": "No file chosen",
    "narrow": "Narrow the list",
}


def list_link(spec: ListSpec, **filters: str) -> str:
    """The address of a list with these filters: always built from the list's own query."""
    return spec.definition.build_query(search=None, filters=filters).url(spec.base_url)


def list_count(spec: ListSpec, **filters: str) -> str:
    """How many rows that address shows: the same rows function the list itself uses."""
    return str(len(spec.rows(filters, "")))


def home_levels(params: dict[str, list[str]]) -> str:
    """The central home: figures grouped into levels (a workspace's own dashboard keeps sections)."""
    from dotmac_ui.figures import resolve_levels

    def count(filters):
        return list_count(TICKET_SPEC, **filters)

    figures = [
        FigureView(
            "Unassigned",
            count({"assignee": "none", "status": "open"}),
            href=list_link(TICKET_SPEC, assignee="none", status="open"),
            level="attention",
        ),
        FigureView(
            "Suspended people",
            list_count(PEOPLE, status="suspended"),
            href=list_link(PEOPLE, status="suspended"),
            level="attention",
        ),
        FigureView(
            "Pending, unassigned",
            count({"status": "pending", "assignee": "none"}),
            href=list_link(TICKET_SPEC, status="pending", assignee="none"),
            level="attention",
        ),
        FigureView(
            "My open",
            count({"assignee": "me", "status": "open"}),
            href=list_link(TICKET_SPEC, assignee="me", status="open"),
            level="work",
        ),
        FigureView(
            "Pending with me",
            count({"assignee": "me", "status": "pending"}),
            href=list_link(TICKET_SPEC, assignee="me", status="pending"),
            level="work",
        ),
        FigureView(
            "Active people",
            list_count(PEOPLE, status="active"),
            href=list_link(PEOPLE, status="active"),
            level="performance",
        ),
        FigureView(
            "Opened",
            count({"month": "this"}),
            "period",
            href=list_link(TICKET_SPEC, month="this"),
            period="This month",
            comparison="Against last month: " + count({"month": "last"}),
            level="performance",
        ),
        FigureView(
            "Closed people",
            state="unavailable",
            retry_href="/home",
            level="performance",
        ),
    ]
    if "empty" in params:
        figures = []
    overrides = {}
    for key in params.get("hide", []):
        overrides[key] = {"hidden": True}
    for pair in params.get("rename", []):
        key, _, label = pair.partition(":")
        overrides.setdefault(key, {})["label"] = label
    for pair in params.get("order", []):
        key, _, order = pair.partition(":")
        if order.isdigit():
            overrides.setdefault(key, {})["order"] = int(order)
    levels = resolve_levels(figures, overrides=overrides)
    return shell(
        frame("Home", str(_macro("figures", "figure_levels")(levels)), actions=False)
    )


def home_page(params: dict[str, list[str]]) -> str:
    if "sections" not in params:
        return home_levels(params)
    empty = "empty" in params
    sections = (
        []
        if empty
        else [
            SectionView(
                "People",
                "/list",
                (
                    FigureView(
                        "Active",
                        list_count(PEOPLE, status="active"),
                        href=list_link(PEOPLE, status="active"),
                    ),
                    FigureView(
                        "Suspended",
                        list_count(PEOPLE, status="suspended"),
                        href=list_link(PEOPLE, status="suspended"),
                    ),
                    FigureView("Closed", state="unavailable", retry_href="/home"),
                ),
            ),
            SectionView(
                "Work",
                "/tickets",
                (
                    FigureView(
                        "My open",
                        list_count(TICKET_SPEC, assignee="me", status="open"),
                        href=list_link(TICKET_SPEC, assignee="me", status="open"),
                    ),
                    FigureView(
                        "Unassigned",
                        list_count(TICKET_SPEC, assignee="none", status="open"),
                        href=list_link(TICKET_SPEC, assignee="none", status="open"),
                    ),
                    FigureView(
                        "Opened",
                        list_count(TICKET_SPEC, month="this"),
                        "period",
                        href=list_link(TICKET_SPEC, month="this"),
                        period="This month",
                        comparison="Against last month: "
                        + list_count(TICKET_SPEC, month="last"),
                    ),
                ),
            ),
            SectionView("Money"),
        ]
    )
    body = str(_macro("figures", "figure_home")(sections))
    return shell(frame("Home", body, actions=False), path="/home")


VALUE_WORDS = {
    "heading": "Statuses",
    "word": "Word",
    "tone": "Colour tone",
    "order": "Order",
    "enabled": "On",
    "meaning": "Means",
    "required": "Always on",
    "move_up": "Move up",
    "move_down": "Move down",
}
VALUE_ERRORS = {
    "word_shared": "Another value already uses this word",
    "required_off": "This value cannot be switched off",
    "default_off": "New records start here, so it cannot be switched off",
    "word_empty": "Enter a word",
}


def values_html() -> str:
    """A tenant-editable list with one edit refused twice: a shared word and a required value switched off."""
    from dotmac_ui.value_list import check_value_list, read_declared

    declared = read_declared(
        [
            {
                "code": "open",
                "word": "Open",
                "tone": "info",
                "meaning": "Work is waiting",
            },
            {
                "code": "waiting",
                "word": "Waiting",
                "tone": "warning",
                "meaning": "Held for a reply",
            },
            {
                "code": "closed",
                "word": "Closed",
                "tone": "neutral",
                "meaning": "Work is finished",
                "optional": False,
            },
            {
                "code": "spare",
                "word": "Spare",
                "tone": "neutral",
                "meaning": "Not used yet",
            },
        ],
        default_for_new="open",
    )
    typed = {
        "waiting": {"word": "open", "tone": "warning", "order": 10, "enabled": True},
        "closed": {"word": "Closed", "tone": "neutral", "order": 20, "enabled": False},
        "spare": {"word": "Spare", "tone": "positive", "order": 30, "enabled": False},
    }
    result = check_value_list(declared, typed)
    rows = []
    for row in declared:
        edit = typed.get(row.code, {})
        errors = result.errors.get(row.code, ())
        rows.append(
            {
                "code": row.code,
                "word": edit.get("word", row.word),
                "tone": edit.get("tone", row.tone),
                "order": edit.get("order", row.order),
                "enabled": edit.get("enabled", True),
                "meaning": row.meaning,
                "optional": row.optional,
                "locked_on": row.default_for_new,
                "error": VALUE_ERRORS.get(errors[0]) if errors else None,
            }
        )
    tones = [
        (t, t.title()) for t in ("neutral", "positive", "info", "warning", "negative")
    ]
    return str(_macro("value_list", "value_list")(rows, tones, VALUE_WORDS))


def settings_page(params: dict[str, list[str]]) -> str:
    groups = [
        {
            "label": "Organisation",
            "active": True,
            "pages": [
                {
                    "label": "Identity",
                    "href": "/settings",
                    "active": True,
                    "allowed": True,
                },
                {"label": "Time and format", "href": "/settings?p=t", "allowed": True},
            ],
        },
        {
            "label": "Access",
            "pages": [{"label": "Roles", "href": "/x", "allowed": True}],
        },
        {
            "label": "Hidden",
            "pages": [{"label": "Secret", "href": "/y", "allowed": False}],
        },
    ]
    from dotmac_ui.settings_parts import visible_groups

    filters = [
        {"label": "All", "href": "/settings", "active": True, "count": 8},
        {"label": "Changed", "href": "/settings?f=c", "count": 2},
        {"label": "Needs attention", "href": "/settings?f=a", "count": 1},
    ]
    w = SETTINGS_WORDS
    cf, imf, chf = (
        _macro("settings_parts", n)
        for n in ("color_field", "image_field", "choice_field")
    )
    notes = _macro("settings_parts", "field_notes")
    adv = _macro("settings_parts", "settings_advanced")
    fields = (
        str(cf("accent", "Accent colour", "#2563eb", words=w))
        + str(notes("Changed", "info", "Used for buttons and links"))
        + str(
            cf(
                "bad",
                "Accent colour (refused)",
                "#2563eb",
                error="Use six hex digits, like #2563eb",
                words=w,
            )
        )
        + str(
            imf(
                "logo",
                "Logo",
                LOGO.replace("%23ffffff", "%23374151") if "logo" in params else None,
                "Current logo",
                "image/png",
                262144,
                "Too large",
                words=w,
            )
        )
        + str(
            imf(
                "logo2",
                "Logo for dark backgrounds",
                LOGO,
                "Current logo for dark backgrounds",
                "image/png",
                262144,
                "Too large",
                error="This file is not an image",
                words=w,
                dark=True,
            )
        )
        + str(
            chf(
                "zone",
                "Time zone",
                (("a", "Africa/Lagos"), ("b", "Africa/Accra"), ("c", "Europe/Paris")),
                "a",
                words=w,
            )
        )
        + str(
            notes(
                "Inherited", "neutral", None, "Switched off by Region", "/settings?p=r"
            )
        )
        + str(
            chf(
                "zone2",
                "Time zone (refused)",
                (("a", "Africa/Lagos"),),
                "a",
                error="Choose a time zone",
                disabled=False,
                words=w,
            )
        )
        + str(
            adv(
                w,
                False,
                caller=lambda: Markup(
                    str(cf("deep", "Advanced colour", "#10b981", words=w))
                ),
            )
        )
    )
    fields += values_html()
    frame_macro = _macro("settings_parts", "settings_frame")
    inner = str(
        frame_macro(
            visible_groups(groups),
            "/settings",
            "",
            filters,
            w,
            caller=lambda: Markup(fields),
        )
    )
    brand = (
        {"name": "Showcase", "logo_url": LOGO}
        if "brand" in params
        else {"name": "Showcase"}
    )
    return shell(frame("Settings", inner, actions=False), brand=brand, path="/settings")


def section(title: str, html: str) -> str:
    return f'<section class="dmui-showcase"><h2>{title}</h2>{html}</section>'


PANEL_STATES = (
    ("filters", "Filters panel open"),
    ("columns", "Columns panel open"),
    ("rowmenu", "Row menu open"),
)


def parts_page(state: str = "") -> str:
    open_columns = toolbar_html(filtered=False).replace(
        '<details class="dmui-toolbar__panel dmui-columns" data-panel>',
        '<details class="dmui-toolbar__panel dmui-columns" data-panel open>',
    )
    open_filters = toolbar_html(filtered=True).replace(
        '<details class="dmui-toolbar__panel dmui-toolbar__filters" data-panel data-active="true">',
        '<details class="dmui-toolbar__panel dmui-toolbar__filters" data-panel data-active="true" open>',
    )
    few = ROWS[:3]
    shown = resolve_columns(CATALOGUE)
    acts = _actions_for(ROWS[1])
    bar = str(
        _macro("actions", "action_bar")(
            acts,
            WORDS,
            "demo",
            "Bayo Adeyemi",
            "1 record",
            ("p001",),
            "page",
            "account C-0002",
        )
    )
    confirm_page = str(
        _macro("actions", "confirm_dialog")(
            acts[1],
            WORDS,
            "demo",
            "Bayo Adeyemi",
            1,
            "1 record",
            ("p001",),
            "page-suspend",
            True,
            "/list",
            "account C-0002",
        )
    )
    results = [
        {
            "label": "Ada Obi",
            "outcome": "done",
            "outcome_label": "Done",
            "href": "/rec/p000",
        },
        {
            "label": "Bayo Adeyemi",
            "outcome": "refused",
            "outcome_label": "Refused",
            "reason": "Already suspended",
        },
        {
            "label": "Chidi Eze",
            "outcome": "changed",
            "outcome_label": "Changed by someone else",
            "reason": "Status is now Closed",
        },
    ]
    result_html = str(
        _macro("actions", "result_list")(results, "1 done, 1 refused, 1 changed")
    )
    secondary = (
        '<form class="dmui-form" method="post" action="/form">'
        + str(
            _macro("form_fields", "text_field")(
                "brand_name", "Brand name", value="Made-up"
            )
        )
        + str(
            _macro("form_fields", "form_actions")(
                "Save",
                "/list",
                "Cancel",
                {
                    "name": "intent",
                    "value": "preview",
                    "label": "Preview",
                    "tone": "info",
                },
            )
        )
        + "</form>"
    )
    stages = {
        "filters": open_filters,
        "columns": open_columns,
        "rowmenu": str(table_html(few, shown, with_menu=True)).replace(
            '<details class="dmui-row-menu" data-row-menu>',
            '<details class="dmui-row-menu" data-row-menu open>',
            1,
        ),
    }
    if state in stages:
        return shell(
            frame(
                "Parts: " + dict(PANEL_STATES)[state],
                f'<section class="dmui-showcase dmui-showcase--stage">{stages[state]}</section><p><a class="dmui-button" href="/parts">Back to parts</a></p>',
                actions=False,
            ),
            path="/parts",
        )
    parts = [
        section(
            "Logo by shape and place (name beside it when under 16px high)",
            logo_samples(),
        ),
        section("Tabs (one count unavailable)", tabs_html(unavailable="c")),
        section("Toolbar, nothing active", toolbar_html(columns=False, switch=None)),
        section("Toolbar, filters and chips active", toolbar_html(filtered=True)),
        section("Action bar (opens a confirmation; focus starts on Cancel)", bar),
        section("Confirmation as a page (no script)", confirm_page),
        section("Result list: done, refused, changed", result_html),
        section(
            "Panels, one state at a time (each opens on its own page)",
            '<p class="dmui-showcase__links">'
            + "".join(
                f'<a class="dmui-button" href="/parts?state={key}">{label}</a> '
                for key, label in PANEL_STATES
            )
            + "</p>",
        ),
        section("Form actions with a second submit (Enter presses Save)", secondary),
        section(
            "Table with row menu, sorted ascending",
            table_html(few, shown, with_menu=True),
        ),
        section(
            "Table, this page selected",
            str(
                _macro("data_table", "selection_banner")(
                    SelectionView("bulk", 60, "page", all_href="/x", clear_href="/y"), 3
                )
            )
            + table_html(
                few,
                shown,
                selection=SelectionView(
                    "bulk", 60, "page", frozenset({"p000", "p001"})
                ),
            ),
        ),
        section(
            "Table, all matching selected",
            table_html(few, shown, selection=SelectionView("bulk", 60, "all")),
        ),
        section(
            "Table, nothing yet",
            table_html([], shown, selection=SelectionView("bulk", 0)),
        ),
        section(
            "Table, no match (filters hide everything)",
            table_html([], shown, selection=SelectionView("bulk", 0), filtered=True),
        ),
        section(
            "Table, failed to load (never shown as empty)",
            table_html([], shown, selection=SelectionView("bulk", 0), failed=True),
        ),
        section("Cards", table_html(few, shown, layout="cards")),
        section("Rows per page 50", pager_html(50)),
        section(
            "Long text",
            table_html(
                [
                    {
                        **ROWS[0],
                        "name": "A very long made-up name that keeps going and going "
                        * 2,
                    }
                ],
                shown,
            ),
        ),
    ]
    return shell(frame("Parts", "".join(parts)), path="/parts")


EXTRA_CSS = """
.logo-samples { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr)); gap: .5rem; }
.logo-sample { display: grid; gap: .25rem; padding: .5rem; border: 1px solid var(--dmui-border-subtle, #e5e7eb); border-radius: .5rem; }
.logo-sample__label { font-size: .75rem; }
.dmui-showcase { display: grid; gap: .5rem; margin-block-end: 1.5rem; }
.dmui-showcase--stage { min-block-size: 30rem; }
.dmui-showcase__links { display: flex; flex-wrap: wrap; gap: .5rem; margin: 0; }
.dmui-showcase > h2 { margin: 0 0 .5rem; font-size: .8rem; color: var(--dmui-text-secondary); font-weight: 600; }
"""


def form_page() -> str:
    steps = _macro("step_list", "step_list")(
        [
            {"label": "Details", "state": "done", "href": "/form"},
            {"label": "Contacts", "state": "current"},
            {"label": "Review", "state": "upcoming"},
        ],
        FORM_WORDS,
    )
    rows = _macro("repeatable_rows", "repeatable_rows")
    contact = lambda row, i: Markup(  # noqa: E731
        str(
            _macro("form_fields", "text_field")(
                f"contact-{i}-name", "Contact name", value=row["name"] if row else ""
            )
        )
        + str(
            _macro("form_fields", "text_field")(
                f"contact-{i}-phone",
                "Phone",
                value=row["phone"] if row else "",
                kind="tel",
            )
        )
    )
    saved = [{"name": "Ada Obi", "phone": "0100 000 0001"}]
    text = _macro("form_fields", "text_field")
    card = _macro("figures", "section_card")
    grid = _macro("figures", "layout_grid")
    cards = "".join(
        str(
            card(
                f"Details {c}",
                caller=lambda c=c: Markup(
                    "".join(
                        str(text(f"card-{c}-{n}", f"Field {c}.{n}", value=f"Value {n}"))
                        for n in range(1, 4 + c % 3 * 3)  # uneven heights
                    )
                ),
            )
        )
        for c in range(1, 5)
    )
    fields = str(grid("form", caller=lambda: Markup(cards))) + "".join(
        str(text(f"field-{n}", f"Field {n}", value=f"Value {n}")) for n in range(1, 13)
    )
    inner = (
        '<form class="dmui-form" method="post" action="/form" data-unsaved-guard>'
        + str(steps)
        + fields
        + str(
            rows(
                "contact",
                saved,
                FORM_WORDS,
                0,
                5,
                1,
                caller=lambda row, i: contact(row, i),
            )
        )
        + str(_macro("form_fields", "form_actions")("Save", "/list", sticky=True))
        + "</form>"
    )
    return shell(frame("Long form", inner, actions=False), path="/form")


def document(body: str, theme: str) -> bytes:
    attr = f' data-dmui-theme="{theme}"' if theme == "dark" else ""
    return (
        '<!doctype html><html lang="en"' + attr + '><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Showcase</title><link rel="icon" href="data:,">'
        '<link rel="stylesheet" href="/static/dotmac-ui/dotmac-ui-1.css">'
        '<link rel="stylesheet" href="/showcase.css"></head><body>'
        + body
        + '<script src="/static/dotmac-ui/js/workspace-menu.js" defer></script>'
        '<script src="/static/dotmac-ui/js/list-select.js" defer></script>'
        '<script src="/static/dotmac-ui/js/actions.js" defer></script>'
        '<script src="/static/dotmac-ui/js/settings.js" defer></script>'
        '<script src="/static/dotmac-ui/js/list-refresh.js" defer></script>'
        '<script src="/static/dotmac-ui/js/messages.js" defer></script>'
        '<script src="/static/dotmac-ui/js/form-parts.js" defer></script>'
        '<script src="/static/dotmac-ui/js/unsaved-guard.js" defer></script>'
        '<script src="/static/dotmac-ui/js/value-list.js" defer></script>'
        '<script src="/static/dotmac-ui/js/panels.js" defer></script>'
        '<script src="/static/dotmac-ui/js/table-fit.js" defer></script>'
        '<script src="/static/dotmac-ui/js/quick-view.js" defer></script>'
        "</body></html>"
    ).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        return

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        params = parse_qs(url.query)
        theme = params.get("theme", ["light"])[0]
        if url.path == "/showcase.css":
            return self._send(200, EXTRA_CSS.encode(), "text/css")
        if url.path.startswith("/static/"):
            target = (STATIC / url.path.removeprefix("/static/")).resolve()
            if STATIC.resolve() in target.parents and target.is_file():
                kind = (
                    mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                )
                return self._send(200, target.read_bytes(), kind)
            return self._send(404, b"", "text/plain")
        if url.path == "/settings" and params.get("set") == ["large"]:
            self.send_response(302)
            self.send_header("Location", "/settings/hub")
            self.end_headers()
            return
        pages = {
            "/": lambda: shell(
                frame(
                    "Showcase",
                    '<p><a href="/list">List page</a> <a href="/parts">Parts</a> <a href="/home">Home figures</a> <a href="/home?sections=1">Home sections</a> <a href="/settings">Settings</a> <a href="/settings?set=large">Settings, 787 values</a> <a href="/form">Long form</a> <a href="/tickets">Tickets</a></p>',
                )
            ),
            "/list": lambda: list_page(params),
            "/parts": lambda: parts_page(params.get("state", [""])[0]),
            "/home": lambda: home_page(params),
            "/settings": lambda: settings_page(params),
            "/settings/hub": lambda: hub_page(params),
            "/form": form_page,
            "/tickets": lambda: tickets_page(params),
        }
        if url.path.startswith("/peek/"):
            kind, _, ident = url.path.removeprefix("/peek/").partition("/")
            body = {"ticket": ticket_peek, "person": person_peek}.get(
                kind, lambda _i: None
            )(ident)
            if body is None:
                return self._send(404, b"", "text/plain")
            return self._send(200, body.encode(), "text/html; charset=utf-8")
        if url.path.startswith("/tickets/"):
            full = ticket_page(url.path.removeprefix("/tickets/"))
            if full is None:
                return self._send(404, b"", "text/plain")
            return self._send(200, document(full, theme), "text/html; charset=utf-8")
        page = pages.get(url.path)
        if page is None and url.path.split("/")[1:2] in (
            ["new"],
            ["rec"],
            ["confirm"],
            ["x"],
            ["y"],
        ):
            # Where the sample's record, create and confirm links point.
            return self._send(
                200,
                document(
                    shell(frame("Not part of the showcase", ""), path=url.path),
                    theme,
                ),
                "text/html; charset=utf-8",
            )
        if page is None:
            return self._send(404, b"", "text/plain")
        try:
            html = page()
        except (
            UnknownListParameter
        ) as error:  # test mode: a link names what the list lacks
            return self._send(400, str(error).encode(), "text/plain; charset=utf-8")
        self._send(200, document(html, theme), "text/html; charset=utf-8")

    def do_POST(self) -> None:  # nothing is stored; an action answers with a message
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 65536))
        code = {
            "/act/suspend": "done",
            "/act/close": "error",
            "/bulk/preview": "info",
        }.get(urlsplit(self.path).path)
        where = "/list?msg=" + str(code)
        path = urlsplit(self.path).path
        if path in ("/list", "/tickets"):
            from urllib.parse import parse_qs as _pq

            spec = PEOPLE if path == "/list" else TICKET_SPEC
            where = columns_target(
                spec.base_url, spec.catalogue, _pq(raw.decode("utf-8", "replace"))
            )
            code = "columns"
        if urlsplit(self.path).path == "/settings/hub":
            code, where = "saved", "/settings/hub?msg=saved"
        if code is None:
            return self._send(204, b"", "text/plain")
        self.send_response(303)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((HOST, args.port), Handler)
    print(f"ui showcase on http://{HOST}:{args.port}/")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
