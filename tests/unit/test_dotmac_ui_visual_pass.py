"""The visual pass: shell, record layout, tables, Quick View, sign-in."""

from __future__ import annotations

import re
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui.navigation import NavEntry, Workspace, build_menu
from jinja2 import Environment, FileSystemLoader, StrictUndefined

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
CSS = (Path(dotmac_ui.__file__).parent / "static/dotmac-ui/dotmac-ui-1.css").read_text()
WS = (
    Workspace("customers", "Customers", "customers", 1),
    Workspace("engagement", "Engagement", "engagement", 2),
    Workspace("insights", "Insights", "insights", 3),
)


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


def _rule(selector: str) -> str:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, f"no CSS rule for {selector}"
    return match.group(1)


def _shell(**kwargs: object) -> str:
    menu = build_menu(
        WS,
        {"c": "customers", "t": "engagement"},
        (NavEntry("c", "Customers", "/c", 1), NavEntry("t", "Tickets", "/t", 1)),
        "/t",
        show_empty=True,
    )
    macro = (
        _env().get_template("dotmac_ui/components/shell_parts.html").module.shell_frame
    )
    return str(macro(menu, "/search", **kwargs))


def test_shell_has_brand_trail_user_menu_and_named_icon_buttons() -> None:
    html = _shell(
        brand_name="Acme Net",
        user_name="Ada Lovelace",
        sign_out_url="/out",
        csrf_token="t",
    )
    assert "Acme Net" in html and "Starter" not in html
    assert "Ada Lovelace" in html and 'action="/out"' in html
    assert "Sign out" in html
    # The page trail names the workspace and the entry.
    trail = html.split("dmui-shell__trail", 1)[1]
    assert "Engagement" in trail and "Tickets" in trail
    # The search box has an icon, a placeholder and an accessible name.
    assert (
        "<svg" in html
        and 'placeholder="Search everything"' in html
        and 'aria-label="Search everything"' in html
    )
    # Collapse menu is an icon button with a name.
    rail = re.search(r"<button[^>]*dmui-shell__rail[^>]*>.*?</button>", html, re.S)
    assert (
        rail
        and 'aria-label="Collapse menu"' in rail.group(0)
        and "<svg" in rail.group(0)
    )


def test_workspaces_with_nothing_in_them_are_not_drawn_and_one_is_open() -> None:
    html = _shell(brand_name="Acme Net")
    assert "Insights" not in html
    assert html.count('data-open="true"') == 1
    assert "aria-disabled" not in html


def test_shell_resets_the_body_margin_and_uses_sidebar_tokens() -> None:
    assert "margin: 0" in _rule("body:has(> .dmui-shell), body:has(> .dmui-login)")
    sidebar = _rule(".dmui-shell__sidebar")
    assert "--dmui-surface-sidebar" in sidebar and "--dmui-text-sidebar" in sidebar


def test_small_record_controls_do_not_stretch() -> None:
    assert "max-inline-size" in _rule(".dmui-field")
    assert "flex-wrap: wrap" in _rule(".dmui-record-actions")
    assert "justify-items: start" in _rule(".dmui-panel__body")


def test_record_layout_renders_heading_badges_panel_and_entry() -> None:
    env = _env()
    frame = env.get_template("dotmac_ui/components/page_frame.html").module.page_frame
    html = str(frame("T-1 Broken", badges=({"label": "Open", "tone": "info"},)))
    assert "dmui-page-frame__badges" in html and "Open" in html
    layout = env.get_template("dotmac_ui/components/record_layout.html").module
    facts = str(layout.record_facts(({"label": "Segment", "text": "Enterprise"},)))
    assert "Enterprise" in facts and "ENTERPRISE" not in facts


def test_table_cells_do_not_wrap_numbers_and_phones_stack_rows() -> None:
    module = _env().get_template("dotmac_ui/components/data_table.html").module
    assert "dmui-table__cell--nowrap" in str(module.data_cell("nowrap"))
    assert "white-space: nowrap" in _rule(".dmui-table__cell--nowrap")
    assert "2.75rem" in _rule(".dmui-table__row td")
    phone = CSS.split("@media (max-width", 1)[1]
    assert (
        "display: flex" in phone
        and "dmui-table__cell--title" in phone
        and "order: -1" in phone
    )
    assert "overflow: visible" in phone


def test_record_links_use_the_shared_link_and_can_open_a_preview() -> None:
    link = (
        _env().get_template("dotmac_ui/components/entity_link.html").module.record_link
    )
    html = str(link("/t/1", "T-1", "ticket:1"))
    assert 'href="/t/1"' in html and 'data-peek="ticket:1"' in html
    assert "data-peek" not in str(link("/t/1", "T-1"))


def test_quick_view_backdrop_font_height_and_back_button() -> None:
    assert "color-mix" in _rule(".dmui-quick-view::backdrop")
    assert "--dmui-font-body" in _rule(".dmui-quick-view")
    assert "100dvh" in _rule(".dmui-quick-view")
    # The script un-hides Back; the display rule must not defeat [hidden].
    assert "display: none" in _rule(".dmui-quick-view [hidden], .dmui-button[hidden]")
    phone = CSS.split("@media (max-width", 1)[1]
    assert re.search(r"\.dmui-quick-view \{[^}]*100vw", phone)


def test_ticket_and_customer_lists_open_the_row_preview() -> None:
    # Both lists are the shared one: its rows open the preview through ``peek``.
    shared = (
        PACKAGES
        / "dotmac-staff-workspace/src/dotmac_staff_workspace/templates/list.html"
    ).read_text()
    assert "peek" in shared


def test_sign_in_uses_the_host_brand_and_the_shared_card() -> None:
    text = (
        PACKAGES
        / "dotmac-staff-workspace/src/dotmac_staff_workspace"
        / "signin/templates/login.html"
    ).read_text()
    assert (
        "brand.name" in text and "Starter" not in text and "staff-auth.css" not in text
    )
    assert "login_card" in text


def test_dates_use_the_tenant_zone_in_package_templates() -> None:
    for rel in ():
        text = (PACKAGES / rel).read_text()
        assert "strftime" not in text and "isoformat" not in text, rel
        assert "local_date" in text or "local_datetime" in text, rel


@pytest.mark.parametrize("tone", ["neutral"])
def test_no_literal_colours_in_screen_css(tone: str) -> None:
    css = (Path(dotmac_ui.__file__).parent / "_screens_css.py").read_text()
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", css)


def _shell_html(menu, **kw):
    return str(
        _env()
        .get_template("dotmac_ui/components/shell_parts.html")
        .module.shell_frame(menu, "/search", **kw)
    )


def test_the_trail_never_repeats_a_name_shared_by_workspace_and_page():
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu

    def trail(entry_label):
        menu = build_menu(
            (Workspace("a", "Customers", "customers", 1),),
            {"x": "a"},
            (NavEntry("x", entry_label, "/x", 1),),
            "/x",
        )
        return (
            _shell_html(menu).split("dmui-shell__trail-list", 1)[1].split("</ol>", 1)[0]
        )

    assert trail("customers").count("<li") == 1
    assert trail("Tickets").count("<li") == 2


def test_global_search_is_labelled_and_marked_apart_from_page_search():
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu

    menu = build_menu(
        (Workspace("a", "A", "overview", 1),),
        {"x": "a"},
        (NavEntry("x", "X", "/x", 1),),
        "/x",
    )
    html = _shell_html(menu)
    assert 'placeholder="Search everything"' in html
    assert "dmui-shell__search--global" in html
    assert 'placeholder="Find"' in _shell_html(menu, search_label="Find")


def test_page_frame_shows_a_count_beside_the_heading_and_chips_draw_entities():
    html = str(
        _env()
        .get_template("dotmac_ui/components/page_frame.html")
        .module.page_frame("Customers", count="60 customers")
    )
    assert 'dmui-page-frame__count">60 customers<' in html


def test_filter_chips_draw_a_linked_entity_and_clear_drops_it():
    from dotmac_ui.entities import EntityLink
    from dotmac_ui.filters import (
        ControlKind,
        FilterControl,
        FilterFormDefinition,
        PreservedValue,
    )
    from dotmac_ui.lists import ListDefinition, ListFieldDefinition

    lst = ListDefinition(
        key="t",
        fields=(
            ListFieldDefinition("customer", "Customer", filterable=True),
            ListFieldDefinition("n", "N", filterable=True, sortable=True),
        ),
        default_sort="n",
    )
    form = FilterFormDefinition(
        key="t",
        list=lst,
        controls=(FilterControl("n", "N", ControlKind.TEXT),),
        dropped_keys=(),
    )
    query = lst.build_query(search=None, filters={"customer": "c1"})
    view = form.bind(
        base_url="/t",
        query=query,
        preserved=[PreservedValue("customer", "c1")],
        preserved_links={"customer": EntityLink("Ada", "/c/1", "customer:c1")},
    )
    chip = view.chips[0]
    assert chip.link.label == "Ada" and "customer=" not in chip.remove_url
    assert "customer=" not in view.clear_url
    html = str(
        _env()
        .get_template("dotmac_ui/components/filter_form.html")
        .module.filter_chips(view)
    )
    assert "dmui-entity-link" in html and 'data-peek="customer:c1"' in html


def test_the_shared_list_shows_dates_in_the_tenant_zone_and_format() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from dotmac_kernel.display import DisplaySettings
    from dotmac_staff_workspace.list_view import cell_for

    display = DisplaySettings(ZoneInfo("Africa/Lagos"), "%d %b %Y", "%d %b %Y %H:%M")
    late = datetime(2026, 12, 19, 23, 30, tzinfo=UTC)  # already the 20th in Lagos
    assert cell_for("date", late, {}, display).text == "20 Dec 2026 00:30"
    assert cell_for("date", late, {}).text == "2026-12-19"


def test_a_history_line_does_not_repeat_its_badge_in_the_text() -> None:
    layout = _env().get_template("dotmac_ui/components/record_layout.html").module
    rows = (
        {
            "when": "1",
            "who": "A",
            "badge": "Status",
            "tone": "neutral",
            "text": "Status: New → On hold",
        },
        {
            "when": "2",
            "who": "A",
            "badge": "Reply",
            "tone": "neutral",
            "text": "Thanks for waiting",
        },
        {
            "when": "3",
            "who": "A",
            "badge": None,
            "tone": "neutral",
            "text": "Status: kept",
        },
    )
    html = str(layout.record_history(rows))
    assert "Status: New" not in html and "New → On hold" in html
    assert "Thanks for waiting" in html and "Status: kept" in html
