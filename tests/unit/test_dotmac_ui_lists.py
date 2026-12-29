"""List contract: normalisation, URL round trip, page numbers.

Ported from the Sub test of the same name; the customer and subscriber lists
that exist only in Sub were left behind.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta


def _definition() -> ListDefinition:
    return ListDefinition(
        key="example",
        fields=(
            ListFieldDefinition("name", "Name", searchable=True, sortable=True),
            ListFieldDefinition("status", "Status", filterable=True),
            ListFieldDefinition("created_at", "Created", sortable=True),
        ),
        default_sort="created_at",
    )


def test_list_definition_owns_normalization_capabilities_and_url_round_trip():
    definition = _definition()

    query = definition.build_query(
        search="  Acme & Sons  ",
        filters={"status": " active "},
        sort_by="name",
        sort_dir="asc",
        page=3,
        per_page=50,
    )

    assert definition.searchable_keys == ("name",)
    assert definition.filterable_keys == ("status",)
    assert definition.sortable_keys == ("name", "created_at")
    assert query.search == "Acme & Sons"
    assert query.filter_value("status") == "active"
    assert query.offset == 100

    url = query.url("/admin/example")
    params = parse_qs(urlsplit(url).query)
    assert params == {
        "search": ["Acme & Sons"],
        "status": ["active"],
        "sort": ["name"],
        "dir": ["asc"],
        "page": ["3"],
        "per_page": ["50"],
    }


def test_sort_change_resets_page_and_preserves_search_filters_and_page_size():
    query = _definition().build_query(
        search="needle",
        filters={"status": "active"},
        page=4,
        per_page=50,
    )

    params = parse_qs(
        urlsplit(query.url("/admin/example", sort_by="name", sort_dir="asc")).query
    )

    assert params["page"] == ["1"]
    assert params["per_page"] == ["50"]
    assert params["search"] == ["needle"]
    assert params["status"] == ["active"]


def test_filter_and_page_size_changes_reset_page_and_keep_canonical_state():
    query = _definition().build_query(
        search="needle",
        filters={"status": "active"},
        page=4,
        per_page=25,
    )

    filtered = parse_qs(
        urlsplit(
            query.url(
                "/admin/example",
                filters={"status": None},
                per_page=50,
            )
        ).query
    )

    assert "status" not in filtered
    assert filtered["search"] == ["needle"]
    assert filtered["page"] == ["1"]
    assert filtered["per_page"] == ["50"]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"filters": {"unknown": "x"}}, "Unsupported filters"),
        ({"sort_by": "unknown"}, "Unsupported sort field"),
        ({"sort_dir": "sideways"}, "sort_dir must be asc or desc"),
        ({"per_page": 20}, "per_page must be one of"),
    ],
)
def test_list_definition_rejects_undeclared_query_state(overrides, message):
    params = {
        "search": None,
        "filters": {},
        "sort_by": None,
        "sort_dir": None,
        "page": 1,
        "per_page": 25,
        **overrides,
    }

    with pytest.raises(ValueError, match=message):
        _definition().build_query(**params)


def test_page_meta_clamps_out_of_range_page_and_builds_compact_navigation():
    query = _definition().build_query(
        search=None,
        filters={},
        page=99,
        per_page=10,
    )

    meta = PageMeta.from_query(query, total_items=101)

    assert meta.page == 11
    assert meta.start_item == 101
    assert meta.end_item == 101
    assert meta.has_previous is True
    assert meta.has_next is False
    assert meta.navigation == (1, None, 10, 11)


def test_empty_page_meta_uses_zero_item_range():
    query = _definition().build_query(
        search=None,
        filters={},
        page=1,
        per_page=25,
    )

    meta = PageMeta.from_query(query, total_items=0)

    assert meta.page == 1
    assert meta.total_pages == 1
    assert meta.start_item == 0
    assert meta.end_item == 0
    assert meta.navigation == (1,)


def test_declared_page_state_travels_with_every_link() -> None:
    from dotmac_ui.lists import ListDefinition, ListFieldDefinition

    definition = ListDefinition(
        key="t",
        fields=(
            ListFieldDefinition("status", "Status", filterable=True),
            ListFieldDefinition("name", "Name", sortable=True),
        ),
        default_sort="name",
        extra_keys=("view", "columns"),
    )
    query = definition.query_from_params(
        {"status": "a", "view": "cards", "columns": "x"}
    )
    assert query.extra_value("view") == "cards"
    for url in (
        query.url("/t", page=2),
        query.url("/t", sort_by="name", sort_dir="asc"),
        query.url("/t", filters={"status": "b"}),
        query.url("/t", per_page=50),
    ):
        assert "view=cards" in url and "columns=x" in url
    assert "view=table" in query.url("/t", extras={"view": "table"})
    assert "view" not in query.url("/t", extras={"view": None})
    with pytest.raises(ValueError):
        definition.query_from_params({"nope": "1"})
    with pytest.raises(ValueError):
        ListDefinition(
            key="t",
            fields=(ListFieldDefinition("name", "Name", sortable=True),),
            default_sort="name",
            extra_keys=("name",),
        )


def test_a_request_is_read_tolerantly_and_a_page_is_cut_from_the_query() -> None:
    from dotmac_ui.lists import ListDefinition, ListFieldDefinition
    from dotmac_ui.tables import columns_target, filter_tabs

    definition = ListDefinition(
        key="t",
        fields=(
            ListFieldDefinition("status", "Status", filterable=True),
            ListFieldDefinition("n", "N", sortable=True),
        ),
        default_sort="n",
        default_sort_dir="asc",
        extra_keys=("view",),
    )
    query = definition.query_from_request(
        {"status": ["a"], "sort": ["n"], "per_page": ["7"], "junk": ["x"], "page": [""]}
    )
    assert query.filter_value("status") == "a" and query.sort_by == "n"
    assert query.per_page == definition.default_per_page
    rows = [{"n": i, "status": "a" if i % 2 else "b"} for i in range(30)]
    page, meta = definition.query_from_request(
        {"page": ["2"], "per_page": ["10"]}
    ).page_of(rows, lambda r, k: r[k])
    assert [r["n"] for r in page] == list(range(10, 20)) and meta.total_pages == 3
    tabs = filter_tabs(
        definition.query_from_request({"status": "a", "view": "cards"}),
        "/t",
        "status",
        [("a", "A"), ("b", "B")],
        lambda f: len([r for r in rows if not f or r["status"] == f.get("status")]),
        all_label="All",
    )
    assert [t.count for t in tabs] == [30, 15, 15]
    assert [t.active for t in tabs] == [False, True, False]
    assert all("view=cards" in t.href for t in tabs)
    catalogue = [{"key": "n"}, {"key": "m"}]
    target = columns_target(
        "/t", catalogue, {"columns": ["n", "m"], "move": ["m:up"], "status": ["a"]}
    )
    assert target == "/t?status=a&columns=m%2Cn"
    assert (
        columns_target("/t", catalogue, {"reset": ["1"], "status": ["a"]})
        == "/t?status=a"
    )
