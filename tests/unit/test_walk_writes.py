"""The walk reader's "only looks" must not be lenient: one planted case for each
way a write was once passed over (a field set on a row, a method of what a
class made, two functions that call each other).
"""

from __future__ import annotations

from typing import Any

import pytest

from scripts import walk_writes


class _Row:
    status = ""


class _Service:
    def __init__(self, db: Any) -> None:
        self.db = db

    def save(self) -> None:
        self.db.add(self)


def _sets_a_stored_row(db: Any) -> None:
    row = db.get(_Row, 1)
    row.status = "done"


def _sets_a_given_row(row: Any) -> None:
    setattr(row, "status", "done")  # noqa: B010 - the case itself


def _sets_what_it_made() -> Any:
    made = _Row()
    made.status = "new"
    return made


def _through_a_service(db: Any) -> None:
    _Service(db).save()


def _first(db: Any, left: int) -> None:
    _second(db, left)
    db.add(left)


def _second(db: Any, left: int) -> None:
    if left:
        _first(db, left - 1)


@pytest.fixture(autouse=True)
def _read_this_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walk_writes, "OURS", ("dotmac_", "app.", "tests."))
    monkeypatch.setattr(walk_writes, "_seen", {})


def test_a_field_set_without_a_flush_is_not_only_looking() -> None:
    assert walk_writes.effect(_sets_a_stored_row).writes is True
    assert walk_writes.effect(_sets_a_given_row).writes is None
    assert walk_writes.effect(_sets_what_it_made).writes is False


def test_a_method_of_what_a_class_made_is_followed() -> None:
    assert walk_writes.effect(_through_a_service).writes is True


def test_a_circle_keeps_no_answer_read_while_it_was_open() -> None:
    assert walk_writes.effect(_first).writes is True
    assert walk_writes.effect(_second).writes is True
