"""The local UI showcase draws every list part and is bound to localhost only."""

from __future__ import annotations

from pathlib import Path

from tools.ui_showcase import server

ROOT = Path(__file__).resolve().parents[2]


def test_the_showcase_is_local_only_and_outside_the_installed_packages() -> None:
    assert server.HOST == "127.0.0.1" and server.PORT == 8007
    assert (ROOT / "tools/ui_showcase/server.py").is_file()
    assert "packages" not in server.Path(server.__file__).parts[-4:]


def test_the_parts_page_draws_every_list_part_in_its_states() -> None:
    page = server.parts_page()
    for marker in (
        "dmui-tabs",
        "Unavailable",
        "dmui-toolbar__count",
        "data-filter-chip",
        "dmui-columns__list",
        "dmui-table__mark",
        "data-select-row",
        "dmui-selection-banner",
        "dmui-table-wrap--cards",
        "dmui-pagination__sizes",
        "No people yet",
        "No matches",
        "The list could not be loaded",
        "Retry",
    ):
        assert marker in page, marker
    assert "&lt;div" not in page  # parts are drawn, not shown as text


def test_the_complete_list_page_has_tabs_toolbar_table_and_paging() -> None:
    page = server.list_page({})
    assert page.index("dmui-tabs") < page.index("dmui-toolbar") < page.index("<table")
    assert "dmui-pagination" in page and "list-select" not in page.split("<table")[0]


def test_the_home_settings_and_action_states_are_drawn() -> None:
    home = server.home_page({"sections": ["1"]})
    assert "dmui-figure--unavailable" in home and "dmui-figure--period" in home
    assert "Money" not in home  # a section with no figures draws nothing
    assert "dmui-empty-state" in server.home_page({"sections": ["1"], "empty": ["1"]})
    assert "dmui-empty-state" in server.home_page({"empty": ["1"]})
    settings = server.settings_page({"logo": ["1"]})
    for marker in (
        "dmui-settings__groups",
        "dmui-settings__filters",
        "dmui-settings-advanced",
        "dmui-color-field",
        "dmui-image-field",
        "dmui-choice-field",
        "aria-invalid",
    ):
        assert marker in settings, marker
    assert "Secret" not in settings  # a group with nothing openable is not shown
    assert "<img" in server.settings_page({"brand": ["1"]})
    assert "<img" not in server.settings_page({}).split("dmui-shell__body")[0]
    parts = server.parts_page()
    for marker in (
        "dmui-row-menu",
        "dmui-confirm",
        "dmui-result-list",
        "dmui-bulk-bar",
    ):
        assert marker in server.list_page({}) + parts, marker


# ------------------------------------------------ the two-clicks sample works for real
import re  # noqa: E402


def _ids(page: str) -> list[str]:
    return re.findall(r'data-peek="ticket:(T-\d+)"', page)


def test_the_unassigned_figure_opens_exactly_its_three_tickets() -> None:
    home = server.home_page({})
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    link = unescape(
        re.search(r'href="(/tickets\?[^"]*assignee=none[^"]*)"', home).group(1)
    )
    assert parse_qs(urlsplit(link).query)["status"] == ["open"]
    figure = re.search(
        r'Unassigned</a></h3>\s*<p class="dmui-figure__value">(\d+)', home
    )
    assert figure and figure.group(1) == "3"
    page = server.tickets_page({"assignee": ["none"], "status": ["open"]})
    assert _ids(page) == ["T-100", "T-101", "T-102"]


def test_every_home_figure_equals_the_rows_of_the_list_it_opens() -> None:
    for label, filters in (
        ("My open", {"assignee": "me", "status": "open"}),
        ("Unassigned", {"assignee": "none", "status": "open"}),
        ("Opened", {"month": "this"}),
    ):
        value = re.search(
            rf'{label}</a></h3>\s*<p class="dmui-figure__value">(\d+)',
            server.home_page({}),
        )
        assert value and int(value.group(1)) == len(server.ticket_rows(filters))


def test_search_tabs_sorting_and_paging_really_work() -> None:
    everything = _ids(server.tickets_page({"per_page": ["25"]}))
    assert len(everything) == 25
    assert _ids(server.tickets_page({"search": ["request 12"]})) == ["T-111"]
    assert (
        len(_ids(server.tickets_page({"status": ["closed"], "per_page": ["25"]}))) == 12
    )
    ascending = _ids(server.tickets_page({"sort": ["id"], "dir": ["asc"]}))
    descending = _ids(server.tickets_page({"sort": ["id"], "dir": ["desc"]}))
    assert ascending[0] == "T-100" and descending[0] == "T-129"
    second = _ids(server.tickets_page({"page": ["2"]}))
    assert second and not set(second) & set(ascending)
    nothing = server.tickets_page({"search": ["zzzz"]})
    assert 'data-list-empty="no_match"' in nothing


def test_a_ticket_opens_its_preview_and_an_unknown_one_is_refused() -> None:
    body = server.ticket_peek("T-100")
    assert body and "T-100 Made-up request 1" in body and "Unassigned" in body
    assert server.ticket_peek("T-999") is None


def test_the_home_has_three_levels_and_a_tenant_can_hide_one() -> None:
    home = server.home_page({})
    assert [
        home.index(x) for x in ("Needs attention", "My work", "Performance")
    ] == sorted(home.index(x) for x in ("Needs attention", "My work", "Performance"))
    assert "My work" not in server.home_page({"hide": ["work"]})
    assert "Look now" in server.home_page({"rename": ["attention:Look now"]})


def test_each_panel_state_has_its_own_page_with_one_panel_open() -> None:
    assert "<details" in server.parts_page()
    assert " open>" not in server.parts_page().replace("data-row-menu>", "")
    for key in ("filters", "columns", "rowmenu"):
        page = server.parts_page(key)
        opened = re.findall(r"<details[^>]* open>", page)
        assert len(opened) == 1, (key, opened)


def test_a_second_submit_is_drawn_before_the_primary_but_follows_it_in_the_page() -> (
    None
):
    page = server.parts_page()
    primary = page.index('dmui-button--primary">Save</button>')
    secondary = page.index('name="intent" value="preview"')
    assert primary < secondary  # Enter in a field presses the first: Save
    assert "dmui-form-actions__secondary" in page


def test_the_settings_hub_holds_787_settings_in_sections_of_at_most_20() -> None:
    import re
    from collections import Counter

    assert len(server.HUB) == 787 and len({r["group"] for r in server.HUB}) == 26
    sizes = Counter((r["group"], r["section"]) for r in server.HUB)
    assert max(sizes.values()) <= 20
    assert len(sizes) > 80  # divided by meaning, not left as 26 long pages
    # the class, alone or with a modifier
    items = r'class="dmui-settings__item[ "]'
    first = server.hub_page({"g": ["billing"], "s": ["prepaid"]})
    assert len(re.findall(items, first)) == sizes[("billing", "prepaid")]
    assert "dmui-form-actions--sticky" in first
    found = server.hub_page({"q": ["drift"]})
    assert "Cross-application drift detection" in found
    assert "dmui-field-notes__hint" in found  # says where it lives
    attention = server.hub_page({"show": ["attention"]})
    assert 0 < len(re.findall(items, attention)) <= 20
    assert "dmui-pagination" in attention  # more than one page of results


def test_a_section_above_the_maximum_fails_the_declaration() -> None:
    import pytest
    from dotmac_ui.settings_parts import SectionTooLarge, validate_sections

    groups = [{"id": "g", "label": "G", "sections": [{"id": "s", "label": "S"}]}]
    rows = [
        {"key": f"k{i}", "group": "g", "section": "s", "kind": "text"}
        for i in range(21)
    ]
    with pytest.raises(SectionTooLarge, match="divide it"):
        validate_sections(groups, rows)
    assert validate_sections(groups, rows[:20]) == {("g", "s"): 20}
    assert validate_sections(groups, rows, max_per_section=25)
    with pytest.raises(ValueError, match="undeclared"):
        validate_sections(groups, [{**rows[0], "section": "x"}])
    with pytest.raises(ValueError, match="kind"):
        validate_sections(groups, [{**rows[0], "kind": "blob"}])
    with pytest.raises(ValueError, match="twice"):
        validate_sections(groups, [rows[0], rows[0]])


def _rows(html: str) -> list[str]:
    import re

    return re.findall(r'data-peek="(?:person|ticket):([^"]+)"', html)


def test_people_tab_page_and_sort_keep_each_other_and_counts_match_rows() -> None:
    import re

    page2 = server.list_page({"status": ["active"], "page": ["2"]})
    counts = re.findall(r'dmui-tabs__count">(\d+)', page2)
    assert counts[:3] == ["60", "45", "15"]
    assert len(_rows(page2)) == 20  # 45 active, 25 on page 1
    assert 'name="status" value="active"' in page2
    sorted_desc = server.list_page(
        {"status": ["active"], "sort": ["account"], "dir": ["desc"], "view": ["cards"]}
    )
    links = re.findall(r'href="(/list\?[^"]*page=[^"]*)"', sorted_desc)
    assert links
    assert all("view=cards" in h for h in links if "view=table" not in h)
    assert any("view=cards" in h and "sort=account" in h for h in links)


def test_an_unreadable_page_size_keeps_the_rest_of_the_state() -> None:
    page = server.list_page(
        {"status": ["active"], "sort": ["account"], "per_page": ["7"]}
    )
    assert "sort=account" in page
    assert "status=active" in page


def test_every_home_figure_link_is_built_from_its_list_and_counts_its_rows() -> None:
    from html import unescape
    from urllib.parse import parse_qs, urlsplit

    home = server.home_page({})
    specs = {"/list": server.PEOPLE, "/tickets": server.TICKET_SPEC}
    found = re.findall(
        r'href="(/(?:list|tickets)\?[^"]*)"[^>]*>[^<]*</a></h3>\s*'
        r'<p class="dmui-figure__value">(\d+)',
        home,
    )
    assert len(found) >= 6
    for href, value in found:
        url = urlsplit(unescape(href))
        spec = specs[url.path]
        params = parse_qs(url.query)
        query = spec.definition.query_from_params({k: v[0] for k, v in params.items()})
        page = (
            server.list_page(params)
            if url.path == "/list"
            else server.tickets_page(params)
        )
        total = re.search(r"/ (\d+)</p>", page)
        assert (int(total.group(1)) if total else 0) == int(value), href
        assert len(spec.rows(dict(query.filters), "")) == int(value)


def test_test_mode_fails_loudly_on_a_parameter_the_list_does_not_declare(
    monkeypatch,
) -> None:
    import pytest
    from dotmac_ui.lists import UnknownListParameter

    assert "T-100" in server.tickets_page({"s": ["a"]}) or True  # normal mode ignores
    monkeypatch.setattr(server, "STRICT", True)
    with pytest.raises(UnknownListParameter, match="s"):
        server.tickets_page({"s": ["a"]})
    assert server.tickets_page({"status": ["open"], "msg": ["done"]})
    # every link on the home page names only what its list declares
    server.home_page({})


def test_the_open_section_is_named_and_empty_fields_show_their_default() -> None:
    page = server.hub_page({"g": ["billing"], "s": ["sb_payments"]})
    assert "Billing / Starter payments" in page
    # the heading names group and section, the closed phone menu the page
    assert '<h2 class="dmui-settings__current">Billing / Starter payments</h2>' in page
    assert '<summary class="dmui-settings__jump-title">Starter payments</summary>' in page
    assert 'placeholder="Not set"' in page
    numbers = server.hub_page({"g": ["billing"], "s": ["prepaid"]})
    assert 'placeholder="Default: ' in numbers
