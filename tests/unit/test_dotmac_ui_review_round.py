"""One search field for a live search, paging only where there is something to
page, the action's name on its confirmation, and a small full-record button on a
phone."""

from __future__ import annotations

import re

import dotmac_ui
from dotmac_ui.filters import ControlKind, FilterControl, FilterFormDefinition
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ENV = Environment(
    loader=FileSystemLoader(str(dotmac_ui.template_dir())),
    autoescape=True,
    undefined=StrictUndefined,
)
LIST = ListDefinition(
    key="things",
    fields=(
        ListFieldDefinition("q", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("name", "Name", sortable=True),
    ),
    default_sort="name",
    default_sort_dir="asc",
)
SEARCH = FilterControl("search", "Find things", ControlKind.SEARCH)


def _macro(template: str, name: str):
    return getattr(
        ENV.get_template(f"dotmac_ui/components/{template}.html").module, name
    )


def _toolbar(controls=(SEARCH,), search: str | None = "ada", **kw) -> str:
    form = FilterFormDefinition(key="things", list=LIST, controls=controls)
    view = form.bind(base_url="/t", query=LIST.build_query(search=search, filters={}))
    return str(_macro("list_toolbar", "list_toolbar")(view, **kw))


def test_a_live_search_alone_is_one_field_with_a_clear_button() -> None:
    html = _toolbar(live_ms=300)
    assert 'type="search"' in html and 'value="ada"' in html
    assert re.search(r'<a [^>]*aria-label="Clear search"[^>]*data-search-clear', html)
    assert "data-filter-chip" not in html and "data-filter-reset" not in html
    assert "Apply" not in html and "Clear filters" not in html
    # Without script the form still submits, on Enter and by a button.
    assert 'method="get"' in html
    assert re.search(r'<noscript><button[^>]*type="submit"', html)
    assert 'data-list-part="chips"' in html


def test_other_lists_keep_their_buttons_and_chips() -> None:
    status = FilterControl("status", "Status", ControlKind.TEXT)
    both = _toolbar((SEARCH, status), live_ms=300)
    for html in (both, _toolbar()):
        assert "data-filter-apply" in html and "data-filter-reset" in html
        assert "data-search-clear" not in html


def _paging(total: int, *, per_page: int = 25) -> str:
    query = LIST.build_query(search=None, filters={}, per_page=per_page)
    meta = PageMeta.from_query(query, total)
    return str(
        _macro("pagination", "pagination")(
            meta, query, "/t", sizes=query.definition.per_page_options
        )
    )


def test_paging_shows_only_when_there_is_something_to_page() -> None:
    for total, per_page in ((0, 25), (6, 25), (10, 10), (6, 100)):
        html = _paging(total, per_page=per_page)
        assert "<nav" not in html, (total, per_page)
        assert "dmui-pagination__summary" in html
    assert "1&ndash;6 / 6" in _paging(6)
    # One page, but a smaller size would still page it.
    assert "dmui-pagination__sizes" in _paging(11)
    assert "dmui-pagination__pages" in _paging(30)
    # A page asked for in the address can be left again.
    query = LIST.build_query(search=None, filters={}, page=2, per_page=25)
    meta = PageMeta.from_query(query, 30)
    assert "<nav" in str(_macro("pagination", "pagination")(meta, query, "/t"))


def test_a_confirmation_is_named_after_its_action() -> None:
    html = str(
        _macro("actions", "confirm_dialog")(
            {
                "code": "go",
                "label": "Close account",
                "confirm": "c",
                "url": "/x",
                "tone": "neutral",
            },
            {"cancel": "Cancel", "confirm": "Confirm"},
            "token",
            "Account",
            1,
            "",
            dialog_id="go",
        )
    )
    assert re.search(r"data-confirm-submit>Close account<", html)


def test_the_full_record_button_is_small_on_a_phone_and_keeps_its_name() -> None:
    html = str(_macro("quick_view", "quick_view_dialog")("/p/{id}"))
    link = re.search(r"<a [^>]*data-qv-open[^>]*>", html).group(0)
    assert 'aria-label="Open full record"' in link
    assert "dmui-quick-view__open-icon" in html
    css = dotmac_ui.stylesheet_path().read_text(encoding="utf-8")
    narrow = css.split(".dmui-quick-view__open-icon { display: none; }")[1][:600]
    assert "max-width: 39.999rem" in narrow
    assert "min-inline-size: 2.75rem; min-block-size: 2.75rem" in narrow
