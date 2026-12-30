#!/usr/bin/env python3
"""Prove an INSTALLED `dotmac-ui` artifact carries the contract it declares.

Run this with the interpreter of a clean virtualenv that has `dotmac-ui`
installed — once against the freshly built wheel, once against the bytes
installed back from the registry. `release-ui.yml` does exactly that, and
`tests/architecture/test_ui_release_contract.py` is the guard that keeps it
doing it.

## Why a script and not two copies of an inline heredoc

The workflow used to carry the smoke twice, inline, and the architecture guard
compensated by counting seam strings. Two copies of a proof drift; the copy that
drifts is the one nobody reads. One file, invoked twice, cannot.

## What is actually proved, and why each half is load-bearing

1. **The subject is the INSTALLED package.** `dotmac_ui.__file__` must resolve
   inside this interpreter's own `site-packages`, never a source checkout.
   This is not hypothetical bookkeeping: a sibling extraction shipped a package
   that resolved its data relative to its SOURCE location, so every check
   passed in the repository and the same check silently proved nothing about
   the artifact a consumer installs. A smoke run from a checkout directory can
   import the checkout; then wheel-content defects are invisible.

2. **Every DECLARED component is proved, not one hand-picked one.** The
   component set is read from the installed `dotmac_ui.COMPONENTS`, so adding a
   component to the contract automatically extends this proof. `map_frame`
   existed on `main` for weeks while the release proof still only exercised
   `empty_state`; enumerating by hand is how that happens.

3. **Resolution goes through a HOST Jinja loader**, a bare `Environment` with
   `StrictUndefined` and none of the kernel's globals. Wheel-content inspection
   proves a file is in the archive; only a loader proves the installed layout
   is addressable at the published template path. Jinja is installed by the
   host, never by `dotmac-ui`.

4. **The rendered markup carries every class the contract declares.** A macro
   that renders but emits different classes is a broken contract that a
   "did it render?" check calls healthy.

5. **The published manifest matches the installed bytes.** `manifest.json` is
   a consumer-facing integrity claim (an air-gapped bundle check, a JS build,
   an nginx pipeline). A manifest whose digest describes a file the wheel does
   not contain is worse than no manifest, so digests, byte sizes and the
   package version are recomputed here from the installed files.
"""

from __future__ import annotations

import re
import sys
import sysconfig
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path


class _ComponentClassParser(HTMLParser):
    """Read CSS classes without mistaking data hooks or text for classes."""

    def __init__(self) -> None:
        super().__init__()
        self.classes: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "class" and value is not None:
                self.classes.update(
                    token for token in value.split() if token.startswith("dmui-")
                )


def _component_classes(rendered: str) -> set[str]:
    parser = _ComponentClassParser()
    parser.feed(rendered)
    parser.close()
    return parser.classes


#: Argument sets each component is rendered with. A component's declared class
#: set is proved against the UNION of its renders, because state modifiers
#: (`--loading`, `--error`, …) are mutually exclusive within one render.
#: Every key must be a declared parameter of that component; unknown keys fail.
_RENDER_CASES: dict[str, tuple[dict[str, object], ...]] = {
    "list_tabs": (
        {"tabs": ({"label": "All", "href": "/all", "count": None, "active": True},)},
    ),
    "empty_state": (
        {
            "title": "No invoices",
            "message": "Create one to begin.",
            "action_label": "New invoice",
            "action_url": "/invoices/new",
        },
    ),
    "map_frame": tuple(
        {
            "canvas_id": "release-smoke-map",
            "label": "Release smoke map",
            "state": state,
            "status_title": "Map state",
            "status_message": "Rendered by the release artifact proof.",
        }
        for state in ("ready", "loading", "empty", "error")
    ),
    "map_view": (
        {
            "map_id": "release-smoke-places",
            "label": "Release smoke places",
            "words": {
                name: name
                for name in (
                    "show_map",
                    "hide_map",
                    "no_background",
                    "refresh_failed",
                    "label",
                    "state",
                    "detail",
                    "position",
                    "show_on_map",
                    "points",
                    "empty",
                    "latitude",
                    "longitude",
                    "use_centre",
                    "file_missing",
                )
            },
            "features": {
                "points": [{"id": "1", "label": "One", "lat": 1.0, "lng": 2.0}],
                "lines": [],
                "areas": [],
            },
            "data_url": "/places",
            "choose": {
                "label": "Choose",
                "lat_name": "lat",
                "lng_name": "lng",
                "lat": None,
                "lng": None,
            },
        },
    ),
    "map_playback": tuple(
        {
            "map_id": "release-smoke-day",
            "label": "Release smoke day",
            "words": {
                name: name
                for name in (
                    "unit",
                    "day",
                    "show",
                    "play",
                    "pause",
                    "time",
                    "no_data",
                    "no_background",
                    "file_missing",
                    "stopped",
                    "moving",
                    "trips",
                    "stops",
                    "gaps",
                    "from_",
                    "to",
                    "distance",
                    "duration",
                    "kilometres",
                    "minutes",
                    "empty",
                )
            },
            "units": [("1", "One")],
            "action": "/day",
            "track": track,
        }
        for track in (
            {
                "positions": [[0, 1.0, 2.0]],
                "parts": [[0, 0]],
                "stops": [{"i": 0, "from": "a", "to": "b", "minutes": 5}],
                "trips": [{"i": 0, "from": "a", "to": "b", "km": 1.0}],
                "gaps": [],
            },
            {"positions": [], "parts": [], "stops": [], "trips": [], "gaps": []},
        )
    ),
    "dashboard_grid": ({"label": "Operations dashboard"},),
    "dashboard_panel": tuple(
        {
            "title": "Dashboard panel",
            "description": "Release artifact proof.",
            "action_label": "View all",
            "action_url": "/admin/items",
            "span": span,
        }
        for span in ("half", "full")
    ),
    "metric_card": tuple(
        {
            "label": "Customers",
            "value": "12,481",
            "primary_detail": "946 active",
            "secondary_detail": "10+ this month",
            "href": "/admin/customers" if index else "",
            "tone": tone,
        }
        for index, tone in enumerate(
            ("neutral", "positive", "info", "warning", "negative")
        )
    ),
    "notice_banner": (
        {
            "title": "What's new",
            "message": "Dashboard metrics have been refreshed.",
            "dismiss_label": "Dismiss announcement",
        },
    ),
    "dashboard_line_chart": (
        {
            "title": "Tickets Performance",
            "description": "SLA health by service team",
            "series": tuple(
                {
                    "label": tone,
                    "tone": tone,
                    "path": "M44 180 L180 140 L320 120 L460 80 L590 50",
                }
                for tone in ("neutral", "positive", "info", "warning", "negative")
            ),
            "range_label": "17 Sep - 16 Oct",
            "filter_label": "Service team",
            "filter_name": "service_team",
            "filter_options": (
                {"value": "all", "label": "All teams", "selected": True},
                {"value": "support", "label": "Support"},
            ),
        },
    ),
    "notification_toast": (
        {
            "title": "You were mentioned",
            "message": "A support team mentioned you on ticket #1842.",
            "action_label": "Open ticket",
            "action_url": "/admin/tickets/1842",
            "dismiss_label": "Dismiss notification",
            "auto_dismiss_ms": 8000,
        },
    ),
    "status_badge": tuple(
        {"label": "Status", "tone": tone}
        for tone in ("neutral", "positive", "info", "warning", "negative")
    ),
    "preformatted_text": (
        {"label": "Text", "text": "one\ntwo"},
        {"label": "Changes", "lines": (("-", "old"), ("+", "new"))},
    ),
    "preview_frame": ({"title": "Preview", "document": "<p>x</p>"},),
}


def _screen_cases() -> dict[str, tuple[dict[str, object], ...]]:
    """Render cases for the shared screen parts, built from the INSTALLED package.

    These macros take objects (a menu, a page, a form), so the arguments are
    made with the installed `dotmac_ui` types rather than written as literals.
    """
    from dataclasses import replace
    from types import SimpleNamespace

    from dotmac_ui.entities import EntityLink, EntityRef
    from dotmac_ui.filters import (
        ControlKind,
        FilterChip,
        FilterControl,
        FilterFormDefinition,
        FilterOption,
    )
    from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu
    from dotmac_ui.previews import Fact, RecordPreview
    from dotmac_ui.relations import Relation
    from dotmac_ui.values import StateValue, StatusView

    definition = ListDefinition(
        key="things",
        fields=(
            ListFieldDefinition("name", "Name", searchable=True, sortable=True),
            ListFieldDefinition("status", "Status", filterable=True),
            ListFieldDefinition("open", "Open", filterable=True),
            ListFieldDefinition("ref_a", "A", filterable=True),
            ListFieldDefinition("ref_b", "B", filterable=True),
            ListFieldDefinition("ref_c", "C", filterable=True),
        ),
        default_sort="name",
        default_sort_dir="asc",
    )
    query = definition.build_query(search="x", filters={"status": "a"}, per_page=10)
    form = FilterFormDefinition(
        key="things",
        list=definition,
        controls=(
            FilterControl("search", "Search", ControlKind.SEARCH),
            FilterControl(
                "status",
                "Status",
                ControlKind.SELECT,
                options=(FilterOption("a", "Active"),),
                primary=True,
            ),
            FilterControl("ref_a", "A", ControlKind.TEXT),
            FilterControl("ref_b", "B", ControlKind.TEXT),
            FilterControl("ref_c", "C", ControlKind.TEXT),
            FilterControl("open", "Open", ControlKind.CHECKBOX),
        ),
    ).bind(base_url="/things", query=query)
    pages = tuple(
        PageMeta.from_query(
            definition.build_query(search=None, filters={}, page=n), 100
        )
        for n in (1, 5)
    )
    menu = build_menu(
        (
            Workspace("a", "A", "overview", 1),
            Workspace("b", "B", "customers", 2),
            Workspace("c", "C", "network", 3),
        ),
        {"x": "a", "y": "b", "z": "b"},
        (
            NavEntry("x", "X", "/x", 1),
            NavEntry("y", "Y", "/y", 1),
            NavEntry("z", "Z", "/y/z", 2, parent="y"),
        ),
        "/y/z",
        show_empty=True,
    )
    menu_single_active = build_menu(
        (Workspace("a", "A", "overview", 1),),
        {"x": "a"},
        (NavEntry("x", "X", "/x", 1),),
        "/x",
    )
    ref = EntityRef("thing", "t1", "Thing")
    ref_plain = EntityRef("thing", "t2", "Other")
    link = EntityLink("Thing", "/things/t1", "thing:t1")
    plain = EntityLink("Other", None, None)
    tones = ("neutral", "positive", "info", "warning", "negative")
    preview = RecordPreview(
        ref,
        StatusView("Active", "positive"),
        (
            Fact("Name", StateValue.present("Thing")),
            Fact("Owner", StateValue.present(ref), "entity"),
            Fact("Other", StateValue.present(ref_plain), "entity"),
            *(
                Fact(tone, StateValue.present(StatusView(tone, tone)), "status")
                for tone in tones
            ),
        ),
        (Relation("r", "Related", StateValue.present(2), "/r", (link, plain)),),
    )
    return {
        "page_frame": (
            {
                "title": "Title",
                "back_href": "/back",
                "back_label": "Back",
                "count": "3",
                "more": (
                    {"label": "Copy", "href": "/copy"},
                    {"label": "Delete", "href": "/delete", "tone": "negative"},
                ),
                "badges": tuple({"label": tone, "tone": tone} for tone in tones),
                "actions": (
                    {"label": "New", "href": "/new", "variant": "primary"},
                    {"label": "Other", "href": "/other", "variant": "secondary"},
                    {"label": "Warn", "href": "/warn", "tone": "warning"},
                    {"label": "End", "href": "/end", "tone": "negative"},
                ),
            },
        ),
        "workspace_menu": (
            {"menu": menu, "search_url": "/search"},
            {"menu": menu_single_active},
        ),
        "shell_frame": tuple(
            {
                "menu": shell_menu,
                "search_url": "/search",
                "query": "q",
                "sign_out_url": "/out",
                "csrf_token": "t",
                "brand_name": "Brand",
                "user_name": "Ada",
                "caller_cells": "<p>page</p>",
            }
            for shell_menu in (menu, menu_single_active)
        ),
        "record_link": (
            {"href": "/t/1", "label": "T-1", "peek": "ticket:1"},
            {"href": "/t/1", "label": "T-1"},
        ),
        "workspace_home": ({"caller_cells": "<p>x</p>"},),
        "shell_icon": ({"name": "menu"},),
        "data_cell": tuple(
            {"kind": kind, "caller_cells": "x"}
            for kind in ("", "nowrap", "title", "end")
        ),
        "record_facts": (
            {
                "facts": (
                    {"label": "A", "text": "x"},
                    {"label": "B", "badge": {"label": "Open", "tone": "info"}},
                    {"label": "C", "link": link},
                    {"label": "D", "link": plain},
                    *preview.facts,
                ),
                "links": {ref: link},
            },
            {"facts": ({"label": "A", "text": "x", "full": True},), "wide": True},
        ),
        "record_panel": (
            {
                "title": "T",
                "tools": ({"label": "E", "href": "/e", "variant": "primary"},),
            },
            {"title": "T", "title_href": "/t", "peek": "thing:t1", "caller_cells": "x"},
            {"title": "T", "caller_cells": "x"},
        ),
        "record_actions": ({"caller_cells": "x"},),
        "record_note": ({"text": "x"},),
        "record_entry": ({"who": "A", "when": "now", "caller_cells": "x"},),
        "login_card": (
            {"title": "T", "action": "/in", "csrf_token": "t", "error": "No"},
            {
                "title": "T",
                "action": "/in",
                "csrf_token": "t",
                "brand": {"name": "B", "logo_url": "/l", "logo_dark_url": "/d"},
            },
            {"title": "T", "action": "/in", "csrf_token": "t", "brand": {"name": "B"}},
        ),
        "search_group": ({"group_id": "g", "caller_cells": "<h2 id='g'>G</h2>"},),
        "workspace_home_group": (
            {"group_id": "g", "caller_cells": "<h2 id='g'>G</h2>"},
        ),
        "filter_form": (
            {"view": form},
            # only a chip that names an entity has its own remove link
            {
                "view": replace(
                    form,
                    chips=(FilterChip("o", "Owner", "B", "/x", link),),
                )
            },
        ),
        "selection_banner": (
            {
                "selection": {
                    "mode": "page",
                    "count": 1,
                    "total": 9,
                    "all_href": "/all",
                    "clear_href": "/clear",
                },
                "page_count": 1,
            },
        ),
        "record_history": (
            {
                "entries": (
                    {
                        "when": "now",
                        "who": "A",
                        "badge": "Open",
                        "tone": "info",
                        "text": "Open: x",
                    },
                    {"when": "now", "who": "", "badge": "", "tone": "", "text": "x"},
                )
            },
        ),
        "record_relation": (
            {
                "rel": {
                    "key": "r",
                    "heads": ("A",),
                    "rows": (
                        (
                            {
                                "kind": "status",
                                "text": "Open",
                                "tone": "info",
                                "href": "",
                            },
                            {"kind": "text", "text": "x", "tone": "", "href": "/x"},
                            {"kind": "text", "text": "", "tone": "", "href": ""},
                        ),
                    ),
                }
            },
        ),
        "file_attributes": (
            {"name": "upload", "id": "f-upload"},
            {
                "name": "upload",
                "id": "f-upload",
                "accept": ".csv",
                "required": True,
                "disabled": True,
                "described_by": "f-upload-hint",
                "invalid": True,
            },
        ),
        "file_field": (
            {"name": "upload", "label": "File"},
            {"name": "upload", "label": "File", "hint": "CSV", "error": "Choose one"},
        ),
        "lookup_field": (
            {
                "name": "n",
                "label": "N",
                "text": "A",
                "options": (("a", "A"),),
                "error": "Required",
            },
        ),
        "data_table": (
            {"columns": ({"key": "name", "label": "Name"},), "rows": ()},
            {
                "columns": (
                    {"key": "name", "label": "Name", "sortable": True},
                    {"key": "n", "label": "N", "align": "end"},
                ),
                "rows": (1,),
                "query": query,
                "base_url": "/things",
                "caller_cells": "<td>cell</td>",
                "layout": "table",
                "row_ids": ("1",),
                "selection": SimpleNamespace(
                    form_id="f", name="ids", mode="page", checked=lambda _id: True
                ),
            },
            {
                "columns": ({"key": "name", "label": "Name"},),
                "rows": (),
                "layout": "cards",
                "filtered": True,
                "clear_url": "/things",
            },
        ),
        "pagination": tuple(
            {"meta": meta, "query": query, "base_url": "/things", "sizes": (25, 50)}
            for meta in pages
        ),
        "entity_link": ({"link": link}, {"link": EntityLink("Thing", None, None)}),
        "relation_panel": (
            {"relations": preview.relations},
            {"relations": ()},
        ),
        "quick_view_body": (
            {
                "preview": preview,
                "href": "/things/t1",
                "links": {ref: link, ref_plain: plain},
            },
        ),
        "quick_view_dialog": ({"peek_url": "/peek/{kind}/{id}"},),
        "text_field": (
            {"name": "n", "label": "N", "error": "Required", "kind": "email"},
        ),
        "csrf_field": ({"token": "t"},),
        "textarea_field": ({"name": "n", "label": "N"},),
        "select_field": ({"name": "n", "label": "N", "options": (("a", "A"),)},),
        "checkbox_field": ({"name": "n", "label": "N"},),
        "form_actions": (
            {"submit_label": "Save", "cancel_href": "/back", "sticky": True},
            *(
                {
                    "submit_label": "Save",
                    "secondary_submit": {
                        "label": "Other",
                        "name": "also",
                        "value": "1",
                        "tone": tone,
                    },
                }
                for tone in ("neutral", "positive", "info", "warning", "negative")
            ),
        ),
    }


def _part_cases() -> dict[str, tuple[dict[str, object], ...]]:
    """Render cases for the list, action, figure and settings parts."""
    from dotmac_ui.entities import EntityLink
    from dotmac_ui.figures import FigureView, LevelView, SectionView
    from dotmac_ui.filters import (
        FilterChip,
        FilterFieldView,
        FilterFormView,
        FilterOption,
    )
    from dotmac_ui.tables import ColumnChoice, ColumnsPanel

    words = {
        key: key
        for key in (
            "cancel confirm more selected title target search search_submit groups "
            "filters advanced remove narrow replace choose none no_match_title "
            "no_match_message failed_title failed_message clear_filters retry "
            "messages dismiss refreshing refresh_failed steps done current upcoming "
            "move_up move_down add remove_row row_added row_removed from to "
            "range_invalid field operator value heading word tone order enabled "
            "meaning required row_moved name choice blank"
        ).split()
    }
    tones = ("neutral", "positive", "info", "warning", "negative")
    actions = tuple(
        {
            "code": tone,
            "label": tone,
            "tone": tone,
            "allowed": True,
            "bulk": True,
            "confirm": "Effect" if tone == "negative" else None,
            "url": "/x",
            "confirm_url": "/x/confirm",
            "fields": (
                {"name": "a", "label": "A", "kind": "textarea"},
                {"name": "b", "label": "B", "kind": "select", "options": ()},
                {"name": "c", "label": "C", "kind": "text"},
            ),
        }
        for tone in tones
    )
    acting = {
        "actions": actions,
        "words": words,
        "csrf_token": "t",
        "subject": "S",
        "count_text": "1",
    }
    results = tuple(
        {"label": "R", "outcome": o, "outcome_label": o, "reason": "why", "href": h}
        for o, h in (("done", "/r"), ("refused", ""), ("changed", ""), ("other", ""))
    )
    figures = (
        FigureView("Live", "0", href="/t"),
        FigureView("Sales", "9", "period", period="This month", comparison="vs"),
        FigureView("Due", state="unavailable", retry_href="/r"),
        FigureView("Open", "2"),
    )
    section = SectionView("People", "/p", figures)
    levels = tuple(
        LevelView(style, style, style, figures)
        for style in ("strong", "normal", "compact")
    )
    groups = (
        {
            "label": "G",
            "active": True,
            "count": 2,
            "pages": (
                {"label": "A", "href": "/a", "active": True},
                {"label": "B", "href": "/b", "active": False},
            ),
        },
        {"label": "One", "pages": ({"label": "C", "href": "/c"},)},
    )
    options = (("a", "A"),)
    fields = (
        FilterFieldView("q", "search", "Search", "q", "x"),
        FilterFieldView(
            "s",
            "select",
            "Status",
            "s",
            "a",
            options=(FilterOption("a", "A"),),
        ),
        FilterFieldView("o", "checkbox", "Open", "o", "1", checked=True),
        FilterFieldView("d", "date", "Day", "d", ""),
    )
    view = FilterFormView(
        key="things",
        action="/things",
        form_id="things",
        fields=fields,
        state=(("sort", "name"),),
        preserved=(),
        chips=(
            FilterChip("s", "Status", "A", "/things"),
            FilterChip("o", "Owner", "B", "/things", EntityLink("B", "/b", None)),
        ),
        clear_url="/things",
    )
    columns = ColumnsPanel(
        "/columns",
        (ColumnChoice("a", "A", True, True), ColumnChoice("b", "B", False)),
        csrf_token="t",  # noqa: S106 -- a render fixture
        page_sizes=(25, 50),
        page_size=25,
    )
    switches = tuple(
        {"table_href": "/t", "cards_href": "/c", "current": current}
        for current in ("auto", "table", "cards")
    )
    return {
        "list_toolbar": ({"view": view, "columns": columns, "switch": switches[0]},),
        "columns_panel": ({"panel": columns},),
        "view_switch": tuple({"switch": switch} for switch in switches),
        "action_bar": (acting,),
        "row_menu": ({**acting, "record_id": "1", "scope": "row"},),
        "confirm_dialog": (
            {
                "action": actions[4],
                "words": words,
                "csrf_token": "t",
                "subject": "S",
                "count": 1,
                "count_text": "1",
                "page": True,
                "dialog_id": "d",
                "cancel_href": "/back",
            },
        ),
        "bulk_bar": (
            {
                "actions": actions,
                "words": words,
                "csrf_token": "t",
                "form_id": "f",
                "preview_url": "/p",
                "selection_text": "1",
            },
        ),
        "result_list": ({"results": results, "summary": "Done"},),
        "figure_card": tuple({"figure": f} for f in figures),
        "figure_section": ({"section": section},),
        "figure_home": ({"sections": (section,)}, {"sections": ()}),
        "figure_levels": ({"levels": levels},),
        "section_card": ({"heading": "H", "link_url": "/h", "link_label": "More"},),
        "layout_grid": tuple(
            {"variant": v} for v in ("small", "large", "aside", "form")
        ),
        "settings_frame": (
            {
                "groups": groups,
                "search_url": "/s",
                "query": "",
                "filters": ({"label": "F", "href": "/f", "active": True, "count": 1},),
                "words": words,
                "current": "Here",
            },
        ),
        "settings_advanced": ({"words": words},),
        "field_notes": tuple(
            {
                "state_label": "Set",
                "state_tone": tone,
                "hint": "h",
                "off_label": off,
                "off_href": href,
                "place_label": "p",
                "place_href": "/p",
            }
            for tone, off, href in (
                *((tone, "off", "/o") for tone in tones),
                ("neutral", "off", None),
            )
        ),
        "color_field": ({"name": "n", "label": "N", "error": "E", "words": words},),
        "image_field": (
            {
                "name": "n",
                "label": "N",
                "current_url": "/i",
                "error": "E",
                "words": words,
                "dark": True,
            },
        ),
        "choice_field": (
            {
                "name": "n",
                "label": "N",
                "options": options,
                "error": "E",
                "words": words,
            },
        ),
        "settings_item": ({"key": "a"}, {"key": "b", "kind": "longtext"}),
        "switch_field": ({"name": "n", "label": "N", "on": True},),
        "brand_mark": (
            {"brand": {"name": "B", "logo_url": "/l", "logo_dark_url": "/d"}},
            {"brand": {"name": "B"}, "place": "signin"},
        ),
        "list_empty": (
            {"words": words, "failed": True, "retry_url": "/r"},
            {"words": words, "filtered": True, "clear_url": "/c"},
            {
                "words": words,
                "empty_title": "None",
                "empty_message": "Nothing",
                "create_label": "New",
                "create_url": "/n",
            },
        ),
        "list_empty_row": ({"colspan": 3, "words": words},),
        "message_host": (
            {
                # a message has no neutral tone
                "messages": tuple({"tone": t, "text": "m"} for t in tones[1:]),
                "words": words,
            },
        ),
        "list_refresh": ({"region_id": "r", "words": words, "retry_url": "/r"},),
        "list_part": ({"name": "table"},),
        "action_section": (
            {
                "code": "a",
                "label": "A",
                "group": "g",
                "open": True,
                "caller_cells": "x",
            },
        ),
        "field_message": ({"name": "a"}, {"name": "a", "text": "No", "swap": True}),
        "shown_when": ({"fields": ("a",), "caller_cells": "x"},),
        "edit_beside": ({"id": "p", "preview": "x", "caller_cells": "x"},),
        "change_preview": (
            {
                "facts": (
                    {"label": "Now", "text": "A"},
                    {"label": "Next", "text": "B", "new": True},
                )
            },
        ),
        "bar_list": ({"bars": (), "empty_title": "none"},),
        "step_list": (
            {
                "steps": tuple(
                    {"label": s, "state": s, "href": "/s"}
                    for s in ("done", "current", "upcoming")
                ),
                "words": words,
            },
        ),
        "repeatable_rows": (
            {"name": "n", "rows": ({},), "words": words, "blank_rows": 1},
        ),
        "match_names": (
            {
                "name": "n",
                "rows": ({"name": "A", "choice": ""},),
                "options": options,
                "words": words,
                "blank_rows": 1,
            },
        ),
        "date_range": (
            {
                "name_from": "a",
                "name_to": "b",
                "label": "L",
                "words": words,
                "error": "E",
            },
        ),
        "condition_rows": (
            {
                "name": "n",
                "fields": options,
                "operators": options,
                "rows": (),
                "words": words,
                "blank_rows": 1,
            },
        ),
        "value_list": (
            {
                "rows": tuple(
                    {
                        "code": tone,
                        "word": tone,
                        "tone": tone,
                        "order": 0,
                        "enabled": True,
                        "meaning": "m",
                        "optional": False,
                        "error": "E",
                    }
                    for tone in tones
                ),
                "tones": tuple((tone, tone) for tone in tones),
                "words": words,
            },
        ),
    }


def _fail(message: str) -> None:
    raise SystemExit(f"dotmac-ui release artifact proof FAILED: {message}")


def _assert_subject_is_the_installed_artifact(module: object) -> Path:
    """The import must have come from this interpreter's site-packages."""
    origin = getattr(module, "__file__", None)
    if origin is None:
        _fail("dotmac_ui has no __file__; it is not an installed package")
    package_dir = Path(str(origin)).resolve().parent

    candidates = {
        Path(path).resolve()
        for key in ("purelib", "platlib")
        if (path := sysconfig.get_paths().get(key))
    }
    if not candidates:
        _fail("this interpreter reports no site-packages path")
    if not any(package_dir.is_relative_to(root) for root in candidates):
        _fail(
            "dotmac_ui was imported from "
            f"{package_dir}, which is not inside this interpreter's "
            f"site-packages ({sorted(str(c) for c in candidates)}). "
            "The proof would be measuring a source checkout, not the artifact."
        )
    return package_dir


def _assert_manifest_matches_the_installed_bytes(module: object) -> None:
    from dotmac_ui.assets import asset_manifest, manifest_path, static_dir

    manifest = asset_manifest()
    declared_version = manifest.get("version")
    actual_version = module.__version__
    if declared_version != actual_version:
        _fail(
            f"manifest declares version {declared_version!r} but the installed "
            f"package reports {actual_version!r}"
        )

    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        _fail("the published manifest lists no assets")

    for entry in assets:
        relpath = str(entry["path"])
        target = static_dir() / relpath
        if not target.is_file():
            _fail(f"manifest names {relpath}, absent from the installed wheel")
        payload = target.read_bytes()
        digest = sha256(payload).hexdigest()
        if digest != entry["sha256"]:
            _fail(
                f"{relpath}: manifest sha256 {entry['sha256']} != installed "
                f"bytes {digest}"
            )
        if len(payload) != entry["bytes"]:
            _fail(
                f"{relpath}: manifest byte size {entry['bytes']} != installed "
                f"{len(payload)}"
            )
        print(f"  manifest asset OK  {relpath}  sha256={digest[:12]}…")

    print(f"  manifest OK        {manifest_path().name} for {actual_version}")


def _added_outside_render(component: object, declared: set[str]) -> set[str]:
    """Classes no server render can produce: ones the component's own script
    writes (the value list's move buttons) and ones its template comment tells
    the caller to put (``class="dmui-form"`` on the caller's own form). Each must
    be named there, in that form."""
    import dotmac_ui

    stem = Path(component.template).stem.replace("_", "-")  # type: ignore[attr-defined]
    script = Path(dotmac_ui.static_dir()) / "dotmac-ui" / "js" / f"{stem}.js"
    template = Path(dotmac_ui.template_dir()) / component.template  # type: ignore[attr-defined]
    comments = " ".join(
        re.findall(r"\{#.*?#\}", template.read_text(encoding="utf-8"), re.DOTALL)
    )
    source = script.read_text(encoding="utf-8") if script.is_file() else ""
    return {
        name
        for name in declared
        if f"'{name}'" in source or f'class="{name}"' in comments
    }


def _never_emitted(
    component: object, components: tuple[object, ...], emitted: set[str]
) -> set[str]:
    """Declared classes no render case produced.

    A contract may include another's whole class set (the toolbar includes the
    filter form's, a bar with a result list the status badge's) so that one
    component names all the CSS it may need. Those are proven by their owner's
    own cases; asking the includer to draw every one of them cannot be met.
    Only a contract contained whole counts, so a class of the includer's own is
    still required of it.
    """
    declared = set(component.classes)  # type: ignore[attr-defined]
    included = _added_outside_render(component, declared)
    for other in components:
        classes = set(other.classes)  # type: ignore[attr-defined]
        if other is not component and classes < declared:
            included |= classes
    return declared - emitted - included


def _assert_every_declared_component_renders(module: object) -> None:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined

    env = Environment(
        loader=FileSystemLoader(module.template_dir()),  # type: ignore[attr-defined]
        autoescape=True,
        undefined=StrictUndefined,
    )

    components = tuple(module.COMPONENTS)  # type: ignore[attr-defined]
    if not components:
        _fail("the installed package declares no components")

    screen_cases = {**_part_cases(), **_screen_cases()}
    for component in components:
        emitted: set[str] = set()
        count = 0
        extras = tuple(getattr(component, "extra_macros", ()))
        for macro_name in (component.macro, *extras):
            cases = _RENDER_CASES.get(macro_name) or screen_cases.get(macro_name)
            if cases is None:
                _fail(
                    f"{macro_name} is published by the installed artifact but "
                    "this proof has no render case for it \u2014 add one rather "
                    "than letting a component ship unproven"
                )
            macro = getattr(env.get_template(component.template).module, macro_name)
            declared = (
                set(component.parameters)
                if macro_name == component.macro
                else set(macro.arguments)
            )
            for kwargs in cases:
                kwargs = dict(kwargs)
                body = kwargs.pop("caller_cells", None)
                unknown = set(kwargs) - declared
                if unknown:
                    _fail(
                        f"{macro_name}: render case passes {sorted(unknown)}, "
                        f"not in the declared signature {sorted(declared)}"
                    )
                if body is not None:
                    kwargs["caller"] = lambda *_args, _body=body: _body
                rendered = str(macro(**kwargs))
                if not rendered.strip():
                    _fail(f"{macro_name} rendered empty markup")
                emitted |= _component_classes(rendered)
                count += 1

        missing = _never_emitted(component, components, emitted)
        if missing:
            _fail(
                f"{component.macro} never emitted its declared classes "
                f"{sorted(missing)}"
            )
        undeclared = emitted - set(component.classes)
        if undeclared:
            _fail(f"{component.macro} emitted undeclared classes {sorted(undeclared)}")
        print(
            f"  component OK       {component.macro} "
            f"({count} render(s), {len(component.classes)} classes)"
        )


def main() -> int:
    import dotmac_ui

    package_dir = _assert_subject_is_the_installed_artifact(dotmac_ui)
    print(f"verifying INSTALLED dotmac-ui {dotmac_ui.__version__} at {package_dir}")

    from dotmac_ui.assets import stylesheet_path, tailwind_preset_path
    from dotmac_ui.theme import bootstrap_script

    for label, path in (
        ("stylesheet", stylesheet_path()),
        ("tailwind preset", tailwind_preset_path()),
    ):
        if not path.is_file():
            _fail(f"{label} missing from the installed artifact ({path})")
        print(f"  packaged asset OK  {path.name}")
    if not bootstrap_script():
        _fail("the theme bootstrap script is empty")

    _assert_manifest_matches_the_installed_bytes(dotmac_ui)
    _assert_every_declared_component_renders(dotmac_ui)

    print(f"dotmac-ui {dotmac_ui.__version__} release artifact proof PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
