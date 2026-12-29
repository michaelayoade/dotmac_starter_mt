"""The kept name of an optional record is a link to its page only where that
record's module is on and the person may see it. Written from that rule; not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_staff_workspace import list_routes, list_view

_COLUMNS = [{"key": "item_ref", "kind": "text", "label": "Item"}]


def test_a_named_cell_is_a_link_and_an_unnamed_one_is_text() -> None:
    rows = [
        {"id": "1", "item_ref": "Cable", "_named": {"item_ref": "/inventory/item/7"}},
        {"id": "2", "item_ref": "Pole"},
    ]
    linked, plain = list_view.rows_view(rows, _COLUMNS)
    assert linked.cells[0].href == "/inventory/item/7"
    assert plain.cells[0].href == ""


def test_an_address_elsewhere_is_not_linked() -> None:
    rows = [{"id": "1", "item_ref": "Cable", "_named": {"item_ref": "//other/x"}}]
    assert list_view.rows_view(rows, _COLUMNS)[0].cells[0].href == ""


@pytest.mark.parametrize(
    ("on", "seen", "linked"),
    [(True, True, True), (False, True, False), (True, False, False)],
)
def test_the_page_is_named_only_for_what_the_person_may_open(
    monkeypatch: pytest.MonkeyPatch, on: bool, seen: bool, linked: bool
) -> None:
    target = SimpleNamespace(
        ctx=None,
        spec=SimpleNamespace(
            reader=SimpleNamespace(
                records=lambda ctx, ids: {i: {} for i in ids} if seen else {}
            )
        ),
    )
    monkeypatch.setattr(
        list_routes,
        "kept_references",
        lambda ctx, code, ids: {"item_ref": ("inventory.item", {"1": "7"})},
    )
    monkeypatch.setattr(list_routes, "open_list", lambda *a: target if on else None)
    monkeypatch.setattr(
        list_routes,
        "resource_of",
        lambda code: SimpleNamespace(record=SimpleNamespace(kind="item")),
    )
    monkeypatch.setattr(list_routes, "record_path", lambda r, kind, i: f"/p/{i}")
    opened = SimpleNamespace(
        spec=SimpleNamespace(code="procurement.order_line"),
        request=None,
        db=None,
        tenant=None,
        party=None,
    )
    (row,) = list_routes.with_names(opened, None, [{"id": "1"}])
    assert row.get("_named") == ({"item_ref": "/p/7"} if linked else None)
