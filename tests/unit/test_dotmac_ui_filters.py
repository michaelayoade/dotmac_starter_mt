"""Declarative filter form: contract, URL round-trip and escaping.

Ported from the Sub test of the same name; pages and areas that exist only in
Sub were left behind, the shared contract and the shared macro stay.
"""

from __future__ import annotations

import re
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

import dotmac_ui
import pytest
from dotmac_ui.filters import (
    ControlKind,
    FilterControl,
    FilterFormDefinition,
    FilterOption,
    HtmxTarget,
    PreservedValue,
)
from dotmac_ui.lists import ListDefinition, ListFieldDefinition
from jinja2 import Environment, FileSystemLoader, StrictUndefined

"""Declarative filter form: contract, URL round-trip, escaping and converted pages."""


LIST = ListDefinition(
    key="things",
    fields=(
        ListFieldDefinition("search", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("view", "View", filterable=True),
        ListFieldDefinition("created_from", "Created from", filterable=True),
        ListFieldDefinition("created_to", "Created to", filterable=True),
        ListFieldDefinition("only_open", "Open only", filterable=True),
        ListFieldDefinition("name", "Name", sortable=True),
    ),
    default_sort="name",
    default_sort_dir="asc",
)


STATUS = FilterControl(
    "status",
    "Status",
    ControlKind.SELECT,
    options=(FilterOption("a", "Active"), FilterOption("b", "Blocked")),
)


FORM = FilterFormDefinition(
    key="things",
    list=LIST,
    controls=(
        FilterControl("search", "Search", ControlKind.SEARCH, placeholder="Find..."),
        STATUS,
        FilterControl(
            "created_from", "Created", ControlKind.DATE_RANGE, end_key="created_to"
        ),
        FilterControl("only_open", "Open only", ControlKind.CHECKBOX),
    ),
)


SCOPE = (PreservedValue("view", "unconfigured"),)


def env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


def draw(view, body: str = "{{ filter_form(view) }}") -> str:
    source = (
        '{% from "dotmac_ui/components/filter_form.html" import filter_form %}' + body
    )
    return env().from_string(source).render(view=view)


def query(**filters):
    search = filters.pop("search", None)
    return LIST.build_query(
        search=search,
        filters=filters,
        sort_by="name",
        sort_dir="desc",
        page=4,
        per_page=50,
    )


def bind(q, **kw):
    kw.setdefault("preserved", SCOPE)
    return FORM.bind(base_url="/admin/things", query=q, **kw)


def params(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query)


def test_control_keys_must_be_filterable_on_the_list():
    with pytest.raises(ValueError, match="not a filterable"):
        FilterFormDefinition(
            key="f", list=LIST, controls=(FilterControl("nope", "N", ControlKind.TEXT),)
        )
    with pytest.raises(ValueError, match="not a filterable"):
        FilterFormDefinition(
            key="f",
            list=LIST,
            controls=(FilterControl("a", "A", ControlKind.DATE_RANGE, end_key="zzz"),),
        )
    # A sort-only field is not a filter either.
    with pytest.raises(ValueError, match="not a filterable"):
        FilterFormDefinition(
            key="f", list=LIST, controls=(FilterControl("name", "N", ControlKind.TEXT),)
        )
    no_search = ListDefinition(
        key="ns",
        fields=(ListFieldDefinition("a", "A", filterable=True, sortable=True),),
        default_sort="a",
    )
    with pytest.raises(ValueError, match="no search"):
        FilterFormDefinition(
            key="f",
            list=no_search,
            controls=(FilterControl("search", "S", ControlKind.SEARCH),),
        )


def test_bind_fails_closed():
    with pytest.raises(ValueError, match="page_size"):
        FORM.bind(base_url="/x", query=query(), page_size=50)
    for invalid_size in (0, -1, True, "50"):
        with pytest.raises(ValueError, match="positive integer"):
            FORM.bind(base_url="/x", values={}, page_size=invalid_size)
    with pytest.raises(ValueError, match="exactly one"):
        FORM.bind(base_url="/x")
    with pytest.raises(ValueError, match="exactly one"):
        FORM.bind(base_url="/x", query=query(), values={})
    with pytest.raises(ValueError, match="application-relative"):
        FORM.bind(base_url="https://elsewhere.example/x", query=query())
    # A filter with no control and no preserved value would be lost on Apply.
    with pytest.raises(ValueError, match="would be lost"):
        FORM.bind(base_url="/x", query=query(view="unconfigured"))
    with pytest.raises(ValueError, match="collide"):
        bind(query(), preserved=(PreservedValue("status", "a"),))
    with pytest.raises(ValueError, match="Duplicate preserved"):
        bind(
            query(),
            preserved=(PreservedValue("view", "a"), PreservedValue("view", "b")),
        )
    other = ListDefinition(
        key="other",
        fields=(ListFieldDefinition("name", "Name", sortable=True),),
        default_sort="name",
    )
    with pytest.raises(ValueError, match="not things"):
        FORM.bind(base_url="/x", query=other.build_query(search=None, filters={}))


def test_runtime_options_are_required_and_exact():
    runtime = FilterFormDefinition(
        key="r",
        controls=(
            FilterControl("srv", "Server", ControlKind.SELECT, runtime_options=True),
        ),
    )
    with pytest.raises(ValueError, match="missing"):
        runtime.bind(base_url="/r", values={})
    with pytest.raises(ValueError, match="do not take"):
        runtime.bind(
            base_url="/r",
            values={},
            runtime_options={"srv": (FilterOption("1", "One"),), "other": ()},
        )
    with pytest.raises(ValueError, match="repeat"):
        runtime.bind(
            base_url="/r",
            values={},
            runtime_options={"srv": (FilterOption("1", "A"), FilterOption("1", "B"))},
        )
    view = runtime.bind(
        base_url="/r",
        values={"srv": "1"},
        runtime_options={"srv": (FilterOption("1", "One"),)},
    )
    assert view.chips[0].value_label == "One"
    # An empty runtime set is legal (no servers yet); the select just has no choices.
    assert (
        runtime.bind(base_url="/r", values={}, runtime_options={"srv": ()})
        .fields[0]
        .options
        == ()
    )


def test_url_round_trip_through_the_list_definition():
    q = query(search="acme", status="a", created_from="2026-01-01", only_open="true")
    view = bind(q)
    chip_urls = {c.key: c.remove_url for c in view.chips}
    assert set(chip_urls) == {"search", "status", "created_from", "only_open"}
    # Every chip URL is a valid list URL: the list contract parses it back, and the
    # preserved scope is still a filter of the rebuilt query.
    for key, url in chip_urls.items():
        rebuilt = LIST.query_from_url(url)
        assert rebuilt.filter_value("view") == "unconfigured"
        assert rebuilt.sort_by == "name" and rebuilt.sort_dir == "desc"
        assert rebuilt.per_page == 50 and rebuilt.page == 1
        expected = {
            "search": rebuilt.search,
            "status": rebuilt.filter_value("status"),
            "created_from": rebuilt.filter_value("created_from"),
            "only_open": rebuilt.filter_value("only_open"),
        }
        assert expected[key] in (None, "")  # the removed one is gone
        assert sum(1 for v in expected.values() if v) == 3  # the rest survive
    assert LIST.query_from_url(view.clear_url).filters == (("view", "unconfigured"),)


def test_chips_remove_exactly_one_filter():
    view = bind(
        query(
            search="acme",
            status="a",
            created_from="2026-01-01",
            created_to="2026-02-01",
        )
    )
    assert [c.key for c in view.chips] == [
        "search",
        "status",
        "created_from",
        "created_to",
    ]
    labels = {c.key: (c.label, c.value_label) for c in view.chips}
    assert labels["status"] == ("Status", "Active")
    assert labels["created_from"] == ("Created from", "2026-01-01")
    assert labels["created_to"] == ("Created to", "2026-02-01")
    for chip in view.chips:
        names = [k for k, _ in params(chip.remove_url)]
        assert chip.key not in names
        for other in view.chips:
            if other.key != chip.key:
                assert other.key in names
        assert "page" in names and dict(params(chip.remove_url))["page"] == "1"


def test_apply_resets_to_page_one_and_clear_keeps_scope_sort_and_size():
    view = bind(query(status="a"))
    assert dict(view.state) == {"sort": "name", "dir": "desc", "per_page": "50"}
    html = draw(view)
    assert 'name="page"' not in html  # Apply returns to page 1
    assert 'name="view" value="unconfigured"' in html
    clear = dict(params(view.clear_url))
    assert clear == {
        "view": "unconfigured",
        "sort": "name",
        "dir": "desc",
        "per_page": "50",
        "page": "1",
    }
    assert "status" not in clear


def test_no_active_filters_means_no_clear_or_chips():
    html = draw(bind(query()))
    assert "data-filter-reset" not in html and "data-filter-chips" not in html
    assert html.count("<form") == 1 and "data-filter-apply" in html


def test_unknown_current_option_is_shown_not_dropped():
    view = bind(query(status="gone"))
    field = next(f for f in view.fields if f.key == "status")
    assert ("gone", "gone (not in list)") in [(o.value, o.label) for o in field.options]
    html = draw(view)
    assert re.search(
        r'<option value="gone" selected>gone \(not in list\)</option>', html
    )
    assert view.chips[0].value_label == "gone"


def test_checkbox_and_dates_round_trip_in_the_form():
    html = draw(bind(query(only_open="true", created_from="2026-01-01")))
    assert re.search(r'name="only_open" value="true" checked', html)
    assert 'name="created_from" value="2026-01-01"' in html
    assert 'name="created_to" value=""' in html
    html = draw(bind(query()))
    assert "checked" not in html


def test_plain_mapping_values_and_no_list_state():
    form = FilterFormDefinition(
        key="plain",
        controls=(
            FilterControl("month", "Month", ControlKind.MONTH),
            FilterControl(
                "min", "Minimum", ControlKind.NUMBER, minimum="0", maximum="9"
            ),
            FilterControl(
                "who",
                "Who",
                ControlKind.LOOKUP,
                options=(FilterOption("u1", "User one"),),
            ),
            FilterControl("note", "Note", ControlKind.TEXT, help_text="Free text"),
            FilterControl("on", "On day", ControlKind.DATE),
        ),
    )
    view = form.bind(
        base_url="/p",
        values={
            "month": "2026-12",
            "min": "3",
            "who": "u1",
            "note": "n",
            "on": "2026-12-01",
        },
    )
    assert view.state == ()
    html = draw(view)
    for needle in (
        'type="month" name="month" value="2026-12"',
        'type="number" name="min" value="3"',
        'min="0"',
        'list="ff-plain-who-list"',
        '<datalist id="ff-plain-who-list"><option value="u1">User one</option>',
        'type="date" name="on" value="2026-12-01"',
    ):
        assert needle in html, needle
    assert dict(params(view.clear_url)) == {}
    assert all("page" not in dict(params(c.remove_url)) for c in view.chips)


def test_htmx_pushes_url_and_keeps_a_plain_get():
    form = FilterFormDefinition(
        key="h",
        form_id="h-form",
        htmx=HtmxTarget("#results", select="#results"),
        controls=(FilterControl("search", "Search", ControlKind.SEARCH),),
    )
    html = draw(form.bind(base_url="/h", values={}))
    assert 'method="get" action="/h"' in html and 'id="h-form"' in html
    assert 'hx-get="/h"' in html and 'hx-target="#results"' in html
    assert 'hx-select="#results"' in html and 'hx-push-url="true"' in html
    assert "hx-trigger" not in html  # nothing auto-submits
    # The bar is refreshed with the results, so chips and Clear never go stale.
    assert 'id="filter-bar-h"' in html
    assert 'hx-select-oob="#filter-bar-h"' in html
    assert 'type="submit" data-filter-apply' in html


def test_caller_block_is_drawn_inside_the_one_form():
    html = draw(
        bind(query()), '{% call filter_form(view) %}<b id="extra">X</b>{% endcall %}'
    )
    assert html.count("<form") == 1
    form = html[html.index("<form") : html.index("</form>")]
    assert 'id="extra"' in form


HOSTILE = '"><script>alert(1)</script>'


def test_hostile_values_labels_and_options_are_escaped():
    form = FilterFormDefinition(
        key="esc",
        controls=(
            FilterControl(
                "search", "S<b>earch</b>", ControlKind.SEARCH, placeholder=HOSTILE
            ),
            FilterControl(
                "pick",
                "Pick" + HOSTILE,
                ControlKind.SELECT,
                runtime_options=True,
                help_text=HOSTILE,
            ),
            FilterControl(
                "who",
                "Who",
                ControlKind.LOOKUP,
                options=(FilterOption(HOSTILE, HOSTILE),),
            ),
        ),
    )
    view = form.bind(
        base_url="/esc",
        values={"search": HOSTILE, "pick": HOSTILE + "x", "who": HOSTILE},
        runtime_options={
            "pick": (FilterOption(HOSTILE, HOSTILE), FilterOption("ok", "<i>ok</i>"))
        },
        preserved=(PreservedValue("scope", HOSTILE),),
    )
    html = draw(view)
    assert "<script>" not in html and "<b>" not in html and "<i>" not in html
    assert html.count("<form") == 1
    # The chip URL encodes the value; the page cannot be broken out of via href.
    for chip in view.chips:
        assert "<" not in chip.remove_url and '"' not in chip.remove_url


def form_html(view) -> str:
    return (
        env()
        .from_string(
            '{% from "dotmac_ui/components/filter_form.html" import filter_form %}'
            "{{ filter_form(view) }}"
        )
        .render(view=view)
    )


def form_names(html: str) -> set[str]:
    return set(re.findall(r'<(?:input|select)\b[^>]*\bname="([^"]+)"', html))


def test_date_range_bounds_and_parent_options():
    view = FilterFormDefinition(
        key="lead",
        controls=(
            FilterControl(
                "stage",
                "Stage",
                ControlKind.SELECT,
                options=(FilterOption("open", "Open", parent_value='sales"&'),),
            ),
            FilterControl(
                "date_from",
                "Date",
                ControlKind.DATE_RANGE,
                end_key="date_to",
                maximum="9999-12-30",
            ),
        ),
    ).bind(base_url="/leads", values={})
    html = draw(view)
    assert html.count('max="9999-12-30"') == 2
    assert 'data-parent-value="sales&#34;&amp;"' in html
    with pytest.raises(ValueError):
        FilterControl("date", "Date", ControlKind.DATE, maximum="2026-02-29")


def test_custom_filter_hooks_are_validated_and_keep_local_fallback():
    definition = FilterFormDefinition(
        key="statement",
        htmx=HtmxTarget(
            "#statement", get_url="/account/statement", push_url=False, outer=True
        ),
        page_size_input_id="rows",
        controls=(
            FilterControl(
                "start",
                "Period",
                ControlKind.DATE_RANGE,
                end_key="end",
                input_id="from-date",
                end_id="to-date",
                required=True,
            ),
            FilterControl(
                "account",
                "Account",
                ControlKind.SELECT,
                options=(FilterOption("open", "Open"),),
                input_id="account-id",
                allow_blank=False,
            ),
        ),
    )
    html = draw(
        definition.bind(
            base_url="/account",
            values={"account": "open"},
            page_size=50,
            page_sizes=(25, 50),
        )
    )
    assert 'action="/account"' in html and 'hx-get="/account/statement"' in html
    assert 'hx-swap="outerHTML"' in html and 'hx-push-url="false"' in html
    assert "hx-select-oob" not in html
    assert 'id="rows"' in html and 'id="account-id"' in html
    assert 'id="from-date" required' in html and 'id="to-date" required' in html
    assert '<option value="">' not in html
    for invalid in (
        "//other.invalid",
        "https://other.invalid",
        "/\\other.invalid",
        "/\n/other.invalid",
    ):
        with pytest.raises(ValueError):
            HtmxTarget("#statement", get_url=invalid)
    with pytest.raises(ValueError):
        FilterControl("status", "Status", ControlKind.TEXT, input_id="invalid id")
    with pytest.raises(ValueError):
        FilterFormDefinition(
            key="duplicate",
            controls=(
                FilterControl(
                    "since",
                    "Period",
                    ControlKind.DATE_RANGE,
                    end_key="until",
                    input_id="date",
                    end_id="date",
                ),
            ),
        )


def test_filter_form_label_and_text_limit_survive_binding():
    definition = FilterFormDefinition(
        key="fleet",
        controls=(
            FilterControl("search", "Search", ControlKind.SEARCH, max_length=120),
        ),
        aria_label='Filter "fleet"',
    )
    html = draw(definition.bind(base_url="/fleet", values={}))
    assert 'aria-label="Filter &#34;fleet&#34;"' in html
    assert 'maxlength="120"' in html
    for kind, size in (
        (ControlKind.DATE, 10),
        (ControlKind.TEXT, 0),
        (ControlKind.SEARCH, -1),
    ):
        with pytest.raises(ValueError, match="max_length"):
            FilterControl("field", "Field", kind, max_length=size)


def test_default_sentinel_is_submitted_without_becoming_an_active_filter():
    options = (FilterOption("all", "All sites"), FilterOption("one", "One site"))
    control = FilterControl(
        "site",
        "Site",
        ControlKind.SELECT,
        options=options,
        allow_blank=False,
        inactive_values=("all",),
    )
    definition = FilterFormDefinition(key="sites", controls=(control,))
    view = definition.bind(base_url="/sites", values={"site": "all"})
    assert 'value="all" selected' in draw(view)
    assert not view.chips and not view.has_active and not view.pagination_params
    assert (
        definition.bind(base_url="/sites", values={"site": "one"}).chips[0].value_label
        == "One site"
    )
    with pytest.raises(ValueError, match="inactive_values"):
        FilterControl(
            "site",
            "Site",
            ControlKind.SELECT,
            options=options,
            inactive_values=("onee",),
        )


def test_native_submit_on_change_does_not_add_htmx_attributes():
    form = FilterFormDefinition(
        key="events",
        controls=(FilterControl("day", "Day", ControlKind.DATE),),
        submit_on_change=True,
    )
    html = draw(form.bind(base_url="/events", values={}))
    assert "data-submit-on-change" in html and "hx-get=" not in html
    assert "onchange=" not in html
    assert 'type="submit"' in html


@pytest.mark.parametrize("name", ["q", "project_search"])
def test_named_search_without_a_list_keeps_the_endpoint_query_key(name):
    definition = FilterFormDefinition(
        key="projects", controls=(FilterControl(name, "Search", ControlKind.SEARCH),)
    )
    view = definition.bind(base_url="/projects", values={name: "A & B"})
    html = draw(view)
    assert f'type="search" name="{name}"' in html
    assert "data-filter-query" in html and 'name="search"' not in html
    assert view.chips[0].remove_url == "/projects"
    assert parse_qsl(view.pagination_params.lstrip("&")) == [(name, "A & B")]


def test_filter_step_preserves_number_input_granularity():
    definition = FilterFormDefinition(
        key="sla",
        controls=(FilterControl("seconds", "Seconds", ControlKind.NUMBER, step=60),),
    )
    assert 'step="60"' in draw(definition.bind(base_url="/sla", values={}))
    for kind, step in [(ControlKind.TEXT, 10), (ControlKind.NUMBER, 0)]:
        with pytest.raises(ValueError, match="step"):
            FilterControl("seconds", "Seconds", kind, step=step)


def test_manual_htmx_search_shares_loading_swap_and_history_with_links():
    definition = FilterFormDefinition(
        key="ledger",
        role="search",
        controls=(FilterControl("search", "Search", ControlKind.SEARCH),),
        htmx=HtmxTarget(
            "#ledger", outer=True, indicator="#ledger-loading", live_links=True
        ),
    )
    html = draw(definition.bind(base_url="/ledger", values={"search": "X & Y"}))
    for attr in (
        'hx-target="#ledger"',
        'hx-indicator="#ledger-loading"',
        'hx-swap="outerHTML"',
        'hx-push-url="true"',
    ):
        assert html.count(attr) == 3
    assert (
        'role="search"' in html
        and "requestSubmit" not in html
        and "hx-sync" not in html
    )
    assert html.count('href="/ledger"') == 2
    with pytest.raises(ValueError):
        HtmxTarget("#ledger", indicator="div")


def _control(key: str, **kw) -> FilterControl:
    return FilterControl(
        key,
        key.title(),
        ControlKind.SELECT,
        options=(FilterOption("a", "A"), FilterOption("b", "B")),
        **kw,
    )


def _many(primary: tuple[str, ...] = ()) -> FilterFormDefinition:
    names = ("status", "view", "owner", "region", "tier")
    fields = tuple(
        ListFieldDefinition(n, n.title(), filterable=True, sortable=n == "status")
        for n in names
    )
    controls = (
        FilterControl("search", "Search", ControlKind.SEARCH),
        *(_control(n, primary=n in primary) for n in names),
    )
    return FilterFormDefinition(
        key="many",
        controls=controls,
        list=ListDefinition(
            key="many",
            fields=(ListFieldDefinition("search", "Search", searchable=True), *fields),
            default_sort="status",
            default_sort_dir="asc",
        ),
    )


def _draw(view, **kw):
    return (
        Environment(
            loader=FileSystemLoader(str(dotmac_ui.template_dir())), autoescape=True
        )
        .get_template("dotmac_ui/components/filter_form.html")
        .module.filter_form(view, **kw)
    )


def test_primary_is_off_by_default_and_search_cannot_be_primary():
    assert FilterControl("status", "S", ControlKind.CHECKBOX).primary is False
    with pytest.raises(ValueError, match="always primary"):
        FilterControl("search", "S", ControlKind.SEARCH, primary=True)


def test_at_most_three_primary_controls():
    assert _many(("status", "view", "owner"))
    with pytest.raises(ValueError, match="at most 3 primary"):
        _many(("status", "view", "owner", "region"))


def test_admin_bar_keeps_search_three_controls_and_apply_on_one_row():
    view = _many(("owner", "region")).bind(base_url="/admin/things", values={})
    assert view.grouped
    assert [f.key for f in view.fields if f.primary] == ["search", "owner", "region"]
    html = _draw(view)
    row, _, more = html.partition('<details class="dmui-filter-form__more"')
    assert 'name="search"' in row and 'name="owner"' in row and 'name="region"' in row
    assert "data-filter-apply" in row
    assert 'name="status"' not in row and 'name="status"' in more
    assert 'name="tier"' in more and "More</summary>" in more


def test_unmarked_definition_keeps_its_first_three_plain_controls():
    view = _many().bind(base_url="/admin/things", values={})
    assert [f.key for f in view.fields if f.primary] == [
        "search",
        "status",
        "view",
        "owner",
    ]


def test_more_filters_counts_active_hidden_filters_and_chips_still_show():
    view = _many(("status",)).bind(
        base_url="/admin/things", values={"status": "a", "tier": "b", "region": "a"}
    )
    assert view.more_active == 2
    html = _draw(view)
    assert "More (2)" in html
    assert html.count("data-filter-chip=") == 3
    assert 'aria-label="Active filters"' in html


def test_every_filter_is_still_in_the_form_and_works_without_javascript():
    view = _many(("status",)).bind(base_url="/admin/things", values={})
    html = _draw(view)
    for key in ("search", "status", "view", "owner", "region", "tier"):
        assert f'name="{key}"' in html
    form = html[html.index("<form") : html.index("</form>")]
    assert "<details" in form and "hx-" not in form.split("<details")[1].split(">")[0]
    assert '<form method="get"' in html and "data-filter-apply" in form


def test_few_controls_need_no_grouping_and_portals_are_unchanged():
    small = FORM.bind(base_url="/admin/things", values={})
    assert not small.grouped and "<details" not in _draw(small)
    portal = replace(_many(("status",)), layout="flat").bind(
        base_url="/reseller/accounts", values={}
    )
    assert not portal.grouped
    html = _draw(portal)
    assert "<details" not in html and "dmui-filter-form__more" not in html
    for key in ("status", "view", "owner", "region", "tier"):
        assert f'name="{key}"' in html


def test_required_control_never_hides():
    controls = (
        _control("a", primary=True),
        _control("b", primary=True),
        _control("c", primary=True),
        _control("req", required=True),
        _control("other"),
    )
    definition = FilterFormDefinition(key="req", controls=controls)
    view = definition.bind(base_url="/admin/x", values={})
    assert {f.key for f in view.fields if f.primary} == {"a", "b", "c", "req"}
    assert "required" in _draw(view).split("<details")[0]
