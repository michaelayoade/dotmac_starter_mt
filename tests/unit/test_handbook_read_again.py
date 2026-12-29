"""A confirmed handbook text can be opened again. Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from dotmac_people.own_details import read_rows

_WHEN = datetime(2026, 1, 5, tzinfo=UTC)


def _doc(title: str, edition: str) -> Any:
    return SimpleNamespace(
        id=uuid4(), title=title, edition=edition, body=f"{title} {edition}"
    )


def test_the_confirmed_version_and_the_one_in_force_are_both_shown() -> None:
    old, new = _doc("Leave", "1"), _doc("Leave", "2")
    assert read_rows([(old, _WHEN)], [new, old]) == (
        ("Leave", "1", "confirmed on 2026-01-05", "Leave 1"),
        ("Leave", "2", "in force now", "Leave 2"),
    )


def test_a_confirmed_version_still_in_force_is_shown_once() -> None:
    one = _doc("Leave", "1")
    assert read_rows([(one, _WHEN)], [one]) == (
        ("Leave", "1", "confirmed on 2026-01-05, in force", "Leave 1"),
    )


def test_a_withdrawn_text_stays_readable_to_who_confirmed_it() -> None:
    gone = _doc("Travel", "1")
    assert read_rows([(gone, _WHEN)], []) == (
        ("Travel", "1", "confirmed on 2026-01-05", "Travel 1"),
    )
