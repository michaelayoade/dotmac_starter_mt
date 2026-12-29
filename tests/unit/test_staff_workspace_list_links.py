"""The shared link builder: addresses for a list's shared operations."""

from __future__ import annotations

import pytest
from dotmac_staff_workspace.list_links import ROUTE_NAMES, ListLinks, safe_code
from dotmac_ui.lists import ListDefinition, ListFieldDefinition


def _path(name: str, **params: str) -> str:
    out = {
        "list_export": "/lists/{code}/export",
        "list_bulk_preview": "/lists/{code}/bulk/preview",
        "list_bulk_run": "/lists/{code}/bulk/run",
        "list_confirm": "/lists/{code}/actions/{action}/{record_id}",
        "list_columns": "/lists/{code}/columns",
    }[name]
    return out.format(**params)


def _links() -> ListLinks:
    return ListLinks(_path, "customers", "/customers")


def _query(**filters: str):
    definition = ListDefinition(
        key="c",
        fields=(
            ListFieldDefinition("search", "Search", searchable=True),
            ListFieldDefinition("status", "Status", filterable=True),
            ListFieldDefinition("name", "Name", sortable=True),
        ),
        default_sort="name",
        default_sort_dir="asc",
        extra_keys=("peek",),
    )
    return definition.build_query(search=None, filters=filters)


def test_the_list_page_is_the_modules_own_route_written_by_list_query() -> None:
    query = _query(status="ACTIVE")
    assert _links().list(query, page=2) == query.url("/customers", page=2)
    assert _links().list(query, page=2).startswith("/customers?")


def test_export_carries_the_same_query_as_the_screen() -> None:
    query = _query(status="ACTIVE")
    assert _links().export(query) == query.url("/lists/customers/export")
    assert "status=ACTIVE" in _links().export(query)


def test_every_shared_operation_sits_under_one_prefix() -> None:
    links = _links()
    for address in (
        links.export(_query()),
        links.bulk_preview(),
        links.bulk_run(),
        links.confirm("suspend", "abc"),
        links.columns(),
    ):
        assert address.startswith("/lists/customers/")


def test_the_confirmation_names_action_and_record() -> None:
    assert _links().confirm("suspend", "r1") == "/lists/customers/actions/suspend/r1"


@pytest.mark.parametrize("bad", ["", "Bad", "a b", "../x", "a/b", "1x", "x;y"])
def test_an_unsafe_code_is_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        safe_code(bad)
    with pytest.raises(ValueError):
        ListLinks(_path, bad, "/x")
    with pytest.raises(ValueError):
        _links().confirm(bad, "r")


def test_every_operation_has_a_route_name() -> None:
    assert set(ROUTE_NAMES) == {
        "export",
        "export_chosen",
        "bulk_preview",
        "bulk_run",
        "choices",
        "confirm",
        "columns",
        "figures",
        "form",
        "form_record",
    }
