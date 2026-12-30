"""The change-list page: exactly what the kernel publishes, or a refusal."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from dotmac_integration.app_feed import (
    MAX_FEED_ITEMS,
    FeedRefused,
    decode_feed_page,
    feed_path,
)
from dotmac_kernel.resource_api import ChangeItem, ChangesPage, Tombstone

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
STAMP = "2026-01-02T03:04:05.000000+00:00"


def _page(**changes):
    page = {
        "items": [_record()],
        "next_cursor": "after-1",
        "has_more": False,
        "horizon": STAMP,
        "fence": "complete",
    }
    page.update(changes)
    return page


def _record(**changes):
    item = {
        "id": "a",
        "version": 1,
        "deleted": False,
        "updated_at": STAMP,
        "record": {"name": "made up"},
    }
    item.update(changes)
    return item


def _refused(body) -> str:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    with pytest.raises(FeedRefused) as caught:
        decode_feed_page(raw)
    return caught.value.code


def test_what_the_kernel_publishes_is_read_deletions_included() -> None:
    published = ChangesPage(
        items=(
            ChangeItem("a", 2, NOW, {"name": "made up"}, None),
            ChangeItem("b", 3, NOW, None, Tombstone("b", 3, NOW, NOW)),
        ),
        next_cursor="after-2",
        has_more=True,
        horizon=NOW,
        fence="complete",
    )
    read = decode_feed_page(json.dumps(published.as_dict()).encode())
    assert [(i.id, i.version, i.deleted) for i in read.items] == [
        ("a", 2, False),
        ("b", 3, True),
    ]
    assert read.items[0].record == {"name": "made up"}
    assert read.items[1].record is None and read.items[1].deleted_at == STAMP
    assert (read.next_cursor, read.has_more) == ("after-2", True)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (json.dumps(_page()).encode()[:-9], "not_json"),
        (b"<html>", "not_json"),
        (b"[]", "unknown_shape"),
        (_page(extra=1), "unknown_shape"),
        ({k: v for k, v in _page().items() if k != "fence"}, "unknown_shape"),
        (_page(items=[_record(extra=1)]), "unknown_shape"),
        (_page(items=[_record(deleted=True)]), "unknown_shape"),
        (_page(items=[_record(deleted="no")]), "unknown_shape"),
        (b'{"items":[],"items":[]}', "unknown_shape"),
        (b'{"items": NaN}', "invalid_value"),
        (_page(items=[_record(version="1")]), "invalid_value"),
        (_page(items=[_record(version=True)]), "invalid_value"),
        (_page(items=[_record(id="")]), "invalid_value"),
        (_page(items=[_record(updated_at="2026-01-02T03:04:05")]), "invalid_value"),
        (_page(next_cursor=""), "invalid_value"),
        (_page(next_cursor="x" * 513), "invalid_value"),
        (_page(horizon="soon"), "invalid_value"),
        (_page(items=[_record(), _record(version=2)]), "repeated_item"),
        (_page(next_cursor=None), "cursor_missing"),
        (_page(items=[], has_more=True), "cursor_stands_still"),
        (
            _page(items=[_record(id=str(n)) for n in range(MAX_FEED_ITEMS + 1)]),
            "too_many_items",
        ),
    ],
)
def test_a_page_that_is_not_exactly_right_is_refused(body, code) -> None:
    assert _refused(body) == code


def test_a_refusal_carries_nothing_from_the_page() -> None:
    with pytest.raises(FeedRefused) as caught:
        decode_feed_page(b'{"name": "Made Up Person"')
    assert "Made Up" not in str(caught.value) and caught.value.__cause__ is None


def test_the_path_takes_no_other_text() -> None:
    assert feed_path("staff-status") == "/api/v1/staff-status/changes"
    with pytest.raises(FeedRefused):
        feed_path("../other")
