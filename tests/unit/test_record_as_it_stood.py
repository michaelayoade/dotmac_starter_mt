"""How a record stood: today's values with what was done since undone, and
refused where that can't be told."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from dotmac_kernel.record_as_it_stood import NotKept, _undone

_NOW = {"a": {"status": "cancelled"}, "b": {"status": "active"}}


def _at(day: int) -> datetime:
    return datetime(2026, 3, day, tzinfo=UTC)


def _changed(day: int, record: str, old: str, new: str) -> tuple:
    change = {"field": "status", "old": old, "new": new}
    return _at(day), "record.changed", record, {"changes": [change]}


def test_the_first_change_since_says_how_it_stood() -> None:
    lines = [
        _changed(2, "a", "paused", "suspended"),
        _changed(3, "a", "suspended", "cancelled"),
    ]
    assert _undone(_NOW, lines, ["status"])["a"]["status"] == "paused"


def test_two_changes_in_one_save_undo_to_the_first() -> None:
    lines = [
        _changed(2, "a", "suspended", "cancelled"),
        _changed(2, "a", "active", "suspended"),
    ]
    assert _undone(_NOW, lines, ["status"])["a"]["status"] == "active"


def test_what_was_made_since_was_not_there() -> None:
    lines = [(_at(2), "record.created", "b", {"changes": []})]
    assert set(_undone(_NOW, lines, ["status"])) == {"a"}


@pytest.mark.parametrize(
    "line",
    [
        (_at(2), "record.deleted", "a", {"changes": []}),
        (_at(2), "record.changed", None, {"count": 3}),
        (
            _at(2),
            "record.changed",
            "a",
            {"changes": [{"field": "status", "private": True}]},
        ),
    ],
    ids=["removed", "in bulk", "private"],
)
def test_what_cannot_be_told_is_refused(line: tuple) -> None:
    with pytest.raises(NotKept):
        _undone(_NOW, [line], ["status"])


def test_what_was_made_and_removed_since_blocks_nothing() -> None:
    lines = [
        (_at(2), "record.created", "c", {"changes": []}),
        (_at(3), "record.deleted", "c", {"changes": []}),
    ]
    assert _undone(_NOW, lines, ["status"]) == _NOW
