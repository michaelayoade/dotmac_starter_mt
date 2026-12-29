"""U2: sort marks, tabs, selection, paging, Columns panel, cards, toolbar."""

from __future__ import annotations

import re
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui.entities import EntityLink
from dotmac_ui.filters import (
    ControlKind,
    FilterControl,
    FilterFormDefinition,
    FilterOption,
    PreservedValue,
)
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
from dotmac_ui.tables import (
    ColumnsPanel,
    SelectionView,
    Tab,
    columns_panel,
    move_column,
    resolve_columns,
)
from dotmac_ui.words import LIST_WORDS
from jinja2 import Environment, FileSystemLoader, StrictUndefined

COMPONENTS = Path(dotmac_ui.template_dir()) / "dotmac_ui" / "components"
ENV = Environment(
    loader=FileSystemLoader(str(dotmac_ui.template_dir())),
    autoescape=True,
    undefined=StrictUndefined,
)


def macro(template: str, name: str):
    return getattr(
        ENV.get_template(f"dotmac_ui/components/{template}.html").module, name
    )


LIST = ListDefinition(
    key="things",
    fields=(
        ListFieldDefinition("search", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("customer", "Customer", filterable=True),
        ListFieldDefinition("name", "Name", sortable=True),
        ListFieldDefinition("created", "Created", sortable=True),
    ),
    default_sort="name",
    default_sort_dir="asc",
)
FORM = FilterFormDefinition(
    key="things",
    list=LIST,
    controls=(
        FilterControl("search", "Find things", ControlKind.SEARCH),
        FilterControl(
            "status",
            "State",
            ControlKind.SELECT,
            options=(FilterOption("a", "Alpha"), FilterOption("b", "Beta")),
        ),
    ),
    dropped_keys=(),
)
COLUMNS = [
    {"key": "pick", "label": "", "kind": "selection"},
    {"key": "name", "label": "Name", "required": True, "default": True},
    {"key": "b", "label": "B", "default": True},
    {"key": "c", "label": "C", "default": True},
    {"key": "d", "label": "D", "default": True},
    {"key": "e", "label": "E", "default": True},
    {"key": "f", "label": "F"},
    {"key": "menu", "label": "", "kind": "actions"},
]


# -- columns: fixed ends, defaults, reveal, order, restore ---------------------


def test_defaults_show_in_catalogue_order_with_fixed_ends_outside_the_choice() -> None:
    shown = resolve_columns(COLUMNS)
    assert shown == ["pick", "name", "b", "c", "d", "e", "menu"]
    limited = resolve_columns(COLUMNS, default_limit=3)
    assert limited == ["pick", "name", "b", "c", "menu"]


def test_a_field_outside_the_default_view_can_be_revealed_and_ordered() -> None:
    shown = resolve_columns(COLUMNS, ["f", "b", "name", "unknown", "menu", "pick", "f"])
    assert shown == ["pick", "f", "b", "name", "menu"]
    assert resolve_columns(COLUMNS, shown) == shown  # restored unchanged


def test_a_required_column_cannot_be_hidden_and_an_unseen_one_never_appears() -> None:
    assert resolve_columns(COLUMNS, ["b"]) == ["pick", "name", "b", "menu"]
    seen = [c for c in COLUMNS if c["key"] != "f"]
    assert "f" not in resolve_columns(seen, ["f", "b"])


def test_move_column_by_keyboard_steps_stops_at_the_edges() -> None:
    assert move_column(["a", "b", "c"], "b", "up") == ["b", "a", "c"]
    assert move_column(["a", "b", "c"], "b", "down") == ["a", "c", "b"]
    assert move_column(["a", "b"], "a", "up") == ["a", "b"]
    assert move_column(["a", "b"], "z", "down") == ["a", "b"]


def test_the_columns_panel_leaves_the_fixed_columns_out_and_leads_with_shown() -> None:
    panel = columns_panel(COLUMNS, ["f", "name"], action="/x/columns", csrf_token="t")
    assert [c.key for c in panel.choices] == ["f", "name", "b", "c", "d", "e"]
    assert [c.visible for c in panel.choices][:3] == [True, True, False]
    html = str(macro("list_toolbar", "columns_panel")(panel))
    assert 'method="post"' in html and 'name="csrf_token" value="t"' in html
    assert 'name="move" value="f:up"' in html and 'name="reset"' in html
    assert 'aria-label="Move F up"' in html
    assert "<script" not in html
    required = re.search(r'<input[^>]*value="name"[^>]*>', html)
    assert required is not None and "disabled" in required.group(0)


# -- table: marks, selection, layout, empty span --------------------------------


def _table(**kw):
    query = LIST.build_query(search=None, filters={})
    cols = [
        {"key": "name", "label": "Name", "sortable": True},
        {"key": "created", "label": "Created", "sortable": True},
        {"key": "plain", "label": "Plain"},
    ]
    rows = kw.pop("rows", ["r1", "r2"])
    return str(
        macro("data_table", "data_table")(
            cols,
            rows,
            query=query,
            base_url="/t",
            caller=lambda row: f"<td>{row}</td>",
            **kw,
        )
    )


def test_sortable_headings_show_a_mark_and_the_active_one_its_direction() -> None:
    html = _table()
    assert html.count('class="dmui-table__mark"') == 2
    assert 'data-mark="asc"' in html and 'data-mark="none"' in html
    assert 'aria-sort="ascending"' in html
    plain = re.search(r"<th[^>]*>\s*Plain\s*</th>", html)
    assert plain is not None


def test_selection_adds_a_fixed_first_column_of_boxes_for_the_bulk_form() -> None:
    sel = SelectionView(
        form_id="bulk", total=42, mode="none", selected=frozenset({"r2"})
    )
    html = _table(selection=sel, row_ids=["r1", "r2"])
    assert html.count("data-select-row") == 2 and "data-select-page" in html
    assert 'form="bulk"' in html and 'name="ids" value="r2"' in html
    assert re.search(r'value="r2"[^>]*checked', html)
    assert not re.search(r'value="r1"[^>]*checked', html)
    empty = _table(selection=sel, row_ids=[], rows=[])
    assert 'colspan="4"' in empty  # three columns plus the selection column


def test_selecting_all_matching_is_offered_as_a_link_and_clears() -> None:
    banner = macro("data_table", "selection_banner")
    page = SelectionView("bulk", 42, "page", all_href="/t?select=all", clear_href="/t")
    html = str(banner(page, 25))
    assert "25 on this page selected" in html and "Select all 42 matching" in html
    everyone = SelectionView("bulk", 42, "all", clear_href="/t")
    assert "All 42 matching selected" in str(banner(everyone, 25))
    assert str(banner(SelectionView("bulk", 42), 25)).strip() == ""
    assert SelectionView("bulk", 3, "all").checked("anything")
    with pytest.raises(ValueError):
        SelectionView("bulk", 1, "some")  # type: ignore[arg-type]


def test_table_or_cards_is_a_class_choice_on_one_set_of_markup() -> None:
    assert "dmui-table-wrap--cards" in _table(layout="cards")
    assert "dmui-table-wrap--rows" in _table(layout="table")
    auto = _table()
    assert "dmui-table-wrap--" not in auto
    css = (dotmac_ui.static_dir() / dotmac_ui.STYLESHEET_RELPATH).read_text()
    assert ".dmui-table-wrap--cards .dmui-table__row" in css
    assert ".dmui-table-wrap--rows .dmui-table" in css


def test_the_switch_marks_the_current_view_and_links_the_other() -> None:
    switch = {
        "table_href": "/t?view=table",
        "cards_href": "/t?view=cards",
        "current": "cards",
    }
    html = str(macro("list_toolbar", "view_switch")(switch))
    assert 'aria-current="true">Cards' in html
    assert 'href="/t?view=table"' in html and 'href="/t?view=cards"' not in html


# -- tabs, rows per page --------------------------------------------------------


def test_tabs_show_true_counts_and_unavailable_never_zero() -> None:
    tabs = (
        Tab("All", "/t", 60, True),
        Tab("Active", "/t?s=a", 42),
        Tab("Closed", "/t?s=c"),
    )
    html = str(macro("list_tabs", "list_tabs")(tabs))
    assert html.count('<a class="dmui-tabs__tab') == 3
    assert ">60<" in html and ">42<" in html
    assert re.search(r"Closed</span> <span[^>]*>Unavailable<", html)
    assert 'aria-current="page"' in html and ">0<" not in html


def test_rows_per_page_are_links_for_the_declared_sizes() -> None:
    query = LIST.build_query(search=None, filters={})
    meta = PageMeta.from_query(query, 60)
    html = str(macro("pagination", "pagination")(meta, query, "/t", sizes=(10, 25, 50)))
    assert 'aria-label="Rows"' in html
    assert "per_page=50" in html and "page=1" in html
    current = re.search(
        r'dmui-pagination__page--current" aria-current="true">(\d+)<', html
    )
    assert current is not None and current.group(1) == str(query.per_page)
    assert "Rows" not in str(macro("pagination", "pagination")(meta, query, "/t"))


# -- toolbar --------------------------------------------------------------------


def _toolbar(**kw):
    query = LIST.build_query(search="ada", filters={"status": "a", "customer": "c1"})
    view = FORM.bind(
        base_url="/t",
        query=query,
        preserved=[PreservedValue("customer", "c1")],
        preserved_links={"customer": EntityLink("Ada Obi", "/c/1", "customer:c1")},
    )
    return view, str(macro("list_toolbar", "list_toolbar")(view, **kw))


def test_toolbar_is_one_form_with_search_and_a_filters_count() -> None:
    view, html = _toolbar()
    assert view.active_count == 2  # status and customer; the search text is not counted
    assert html.count("<form") == 1
    assert 'type="search"' in html and 'name="status"' in html
    assert re.search(r"Filters <span[^>]*>2</span>", html)
    assert "Find things" in html
    assert "<script" not in html and "style=" not in html


def test_toolbar_shows_chips_and_reset() -> None:
    view, html = _toolbar()
    assert "dmui-entity-link" in html and 'data-filter-chip="customer"' in html
    assert f'href="{view.clear_url.replace("&", "&amp;")}"' in html
    quiet = FORM.bind(base_url="/t", query=LIST.build_query(search=None, filters={}))
    plain = str(macro("list_toolbar", "list_toolbar")(quiet))
    assert "data-filter-reset" not in plain and "dmui-toolbar__count" not in plain


def test_toolbar_draws_the_columns_panel_and_switch_when_given() -> None:
    panel = ColumnsPanel(
        "/t/columns", columns_panel(COLUMNS, ["name"], action="/c").choices
    )
    _, html = _toolbar(
        columns=panel,
        switch={"table_href": "/a", "cards_href": "/b", "current": "table"},
    )
    assert "Columns" in html and "dmui-view-switch" in html


# -- words ----------------------------------------------------------------------


def test_every_visible_word_has_an_id_and_the_template_default_matches() -> None:
    pattern = re.compile(r"w\.get\('([a-z_.]+)', '([^']*)'\)")
    seen: dict[str, str] = {}
    for name in ("data_table", "pagination", "list_tabs", "list_toolbar", "figures"):
        for word_id, default in pattern.findall(
            (COMPONENTS / f"{name}.html").read_text()
        ):
            assert LIST_WORDS[word_id] == default, word_id
            seen[word_id] = default
    assert set(LIST_WORDS) >= set(seen)
    assert set(seen) == set(LIST_WORDS), set(LIST_WORDS) - set(seen)


def test_a_host_can_replace_any_word_by_id() -> None:
    tabs = (Tab("A", "/t", None),)
    html = str(macro("list_tabs", "list_tabs")(tabs, words={"list.unavailable": "n/a"}))
    assert ">n/a<" in html and "Unavailable" not in html


def test_the_parts_carry_no_inline_style_or_script_and_no_typed_words() -> None:
    for name in ("list_tabs", "list_toolbar", "data_table", "pagination"):
        text = (COMPONENTS / f"{name}.html").read_text()
        assert "style=" not in text and "<script" not in text, name
        assert "onclick" not in text, name


def test_the_selection_script_is_published_and_external() -> None:
    manifest = dotmac_ui.asset_manifest()
    assert "dotmac-ui/js/list-select.js" in {a["path"] for a in manifest["assets"]}


def test_the_switch_follows_the_screen_when_nothing_is_chosen() -> None:
    switch = {"table_href": "/a", "cards_href": "/b", "current": "auto"}
    html = str(macro("list_toolbar", "view_switch")(switch))
    assert "dmui-view-switch__item--wide-current" in html
    assert "dmui-view-switch__item--narrow-current" in html
    assert "aria-current" not in html and 'href="/a"' in html and 'href="/b"' in html
    css = (dotmac_ui.static_dir() / dotmac_ui.STYLESHEET_RELPATH).read_text()
    assert "@media (min-width: 40rem)" in css and "--narrow-current" in css


def test_tabs_stay_on_one_line_and_scroll_inside_themselves() -> None:
    css = (dotmac_ui.static_dir() / dotmac_ui.STYLESHEET_RELPATH).read_text()
    rule = re.search(r"\.dmui-tabs \{[^}]*\}", css)
    assert rule and "flex-wrap: nowrap" in rule.group(0)
    assert "overflow-x: auto" in rule.group(0)
    script = (dotmac_ui.static_dir() / "dotmac-ui/js/list-select.js").read_text()
    assert "scrollLeft" in script


def test_unsorted_marks_are_not_faded_and_heading_box_aligns_with_row_boxes() -> None:
    css = (dotmac_ui.static_dir() / dotmac_ui.STYLESHEET_RELPATH).read_text()
    none_rule = re.search(r'\[data-mark="none"\]::before \{[^}]*\}', css)
    assert none_rule and "opacity" not in none_rule.group(0)
    assert "color: var(--dmui-text-secondary)" in none_rule.group(0)
    assert "th.dmui-table__select, .dmui-table__row td.dmui-table__select" in css


def test_action_parts_are_registered_with_their_stylesheet_and_script() -> None:
    assert dotmac_ui.ACTION_PARTS in dotmac_ui.COMPONENTS
    css = (dotmac_ui.static_dir() / dotmac_ui.STYLESHEET_RELPATH).read_text()
    assert ".dmui-row-menu__list" in css and ".dmui-confirm" in css
    paths = {a["path"] for a in dotmac_ui.asset_manifest()["assets"]}
    assert "dotmac-ui/js/actions.js" in paths


def test_a_row_menu_keeps_its_confirmations_outside_the_details() -> None:
    action = {
        "code": "x",
        "tone": "neutral",
        "label": "X",
        "allowed": True,
        "url": "/a",
        "confirm": "E",
        "confirm_url": "/c",
    }
    html = str(
        macro("actions", "row_menu")(
            [action],
            {"more": "M", "cancel": "C", "confirm": "K"},
            "t",
            "S",
            "1",
            "r1",
            "row-r1",
        )
    )
    assert html.index("</details>") < html.index("<dialog")


def test_settings_parts_and_logo_slots_are_registered_and_inert_without_a_logo() -> (
    None
):
    assert dotmac_ui.SETTINGS_FRAME in dotmac_ui.COMPONENTS
    assert dotmac_ui.BRAND_MARK in dotmac_ui.COMPONENTS
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu

    menu = build_menu(
        (Workspace("a", "A", "overview", 1),),
        {"x": "a"},
        (NavEntry("x", "X", "/x", 1),),
        "/x",
    )
    shell = macro("shell_parts", "shell_frame")
    old = str(shell(menu, "/s", brand_name="Acme"))
    named = str(shell(menu, "/s", brand={"name": "Acme"}))
    logo = str(shell(menu, "/s", brand={"name": "Acme", "logo_url": "/l.png"}))
    assert "Acme" in old and "dmui-brand-mark__name" in named
    assert "<img" in logo and "<img" not in named
    login = macro("login_card", "login_card")
    assert "dmui-brand-mark" not in str(login("T", "/in", "t"))
    assert "dmui-brand-mark" in str(login("T", "/in", "t", brand={"name": "Acme"}))
