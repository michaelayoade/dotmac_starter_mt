"""The records held differently: missing on either side, older or newer here;
what changed after the other list was asked for is left alone. Written new,
not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from dotmac_integration.differences import differing

ASKED = datetime(2026, 1, 2, tzinfo=UTC)
BEFORE = ASKED - timedelta(days=1)
AFTER = ASKED + timedelta(minutes=1)


def _said(record: str, version: int, deleted: bool = False) -> dict[str, object]:
    return {"id": record, "version": version, "deleted": deleted}


def test_each_difference_is_one_row() -> None:
    theirs = [_said("new", 1), _said("same", 2), _said("moved", 3)]
    ours = {"same": (2, BEFORE), "moved": (1, BEFORE), "extra": (1, BEFORE)}
    assert differing(theirs, ours, asked_at=ASKED, complete=True) == [
        ("extra", "", "1", "Not there"),
        ("moved", "3", "1", "Older here"),
        ("new", "1", "", "Not here"),
    ]


def test_later_changes_and_removals_never_seen_are_no_difference() -> None:
    theirs = [_said("gone", 2, deleted=True), _said("busy", 1)]
    ours = {"busy": (2, AFTER), "fresh": (1, AFTER)}
    assert differing(theirs, ours, asked_at=ASKED, complete=True) == []


def test_a_list_read_in_part_says_nothing_is_missing_there() -> None:
    found = differing([], {"a": (1, BEFORE)}, asked_at=ASKED, complete=False)
    assert [row[3] for row in found] == ["The other list was too long to read whole"]
