"""E80: a later change to the sealed history shows; a lawful removal is named."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import history_seals as seals


def _row(**changed):
    held = dict.fromkeys(seals._FIELDS)
    held.update(
        id=uuid4(),
        action="x",
        details={"b": 2, "a": 1},
        created_at=datetime(2027, 1, 1, 10, tzinfo=UTC),
    )
    held.update(changed)
    return SimpleNamespace(**held)


def test_a_rows_hash_holds_until_the_row_changes() -> None:
    row = _row()
    same = SimpleNamespace(**{**vars(row), "details": {"a": 1, "b": 2}})
    other = SimpleNamespace(**{**vars(row), "action": "y"})
    assert seals.row_hash(row) == seals.row_hash(same)
    assert seals.row_hash(row) != seals.row_hash(other)


@pytest.mark.parametrize(
    ("there", "excused", "found"),
    [
        ({"a": "1", "b": "2"}, set(), (0, 0, 0, 0)),
        ({"a": "1"}, set(), (1, 0, 0, 0)),
        ({"a": "1", "b": "9"}, set(), (0, 1, 0, 0)),
        ({"a": "1", "b": "2", "c": "3"}, set(), (0, 0, 1, 0)),
        ({"a": "1"}, {"b"}, (0, 0, 0, 1)),
        ({"a": "9"}, {"b"}, (0, 1, 0, 1)),
    ],
)
def test_what_is_found_in_an_hour(there, excused, found) -> None:
    assert seals._compare({"a": "1", "b": "2"}, there, excused) == found


def test_a_seal_covers_the_seal_before() -> None:
    held = {
        "previous": "",
        "tenant_id": uuid4(),
        "number": 2,
        "kind": "hour",
        "lower_at": None,
        "upper_at": datetime(2027, 1, 1, 11, tzinfo=UTC),
        "entries": {"a": "1"},
        "note": "",
        "by": "",
    }
    one = seals.seal_hash(SimpleNamespace(**held))
    assert one != seals.seal_hash(SimpleNamespace(**{**held, "previous": "0" * 64}))


def test_a_removal_says_why_and_who() -> None:
    with pytest.raises(ValueError):
        seals.record_lawful_removal(None, uuid4(), [uuid4()], why=" ", by="p")  # type: ignore[arg-type]


def test_a_line_that_comes_late_is_sealed_by_itself(monkeypatch) -> None:
    held, late = _row(), _row()
    added: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(seals, "_rows", lambda *a: [held, late])
    monkeypatch.setattr(
        seals,
        "_append",
        lambda db, tenant, kind, entries, **k: added.append((kind, dict(entries))),
    )
    db = SimpleNamespace(scalars=lambda query: [{str(held.id): "1"}])
    seals._seal_late(db, uuid4(), datetime(2027, 1, 1, 11, tzinfo=UTC))  # type: ignore[arg-type]
    assert added == [(seals.LATE, {str(late.id): seals.row_hash(late)})]


def test_a_line_more_than_a_day_older_than_its_late_seal_was_added() -> None:
    upper = datetime(2027, 1, 3, 11, tzinfo=UTC)
    rows = [
        _row(created_at=datetime(2027, 1, 3, 9, tzinfo=UTC)),
        _row(created_at=datetime(2027, 1, 1, 9, tzinfo=UTC)),
        _row(created_at=None),
    ]
    assert seals._too_old(rows, upper) == 2


def test_a_failing_seal_does_not_skip_the_check(monkeypatch) -> None:
    saved: list[object] = []
    db = SimpleNamespace(
        scalars=lambda query: [uuid4()], scalar=lambda query: None, add=saved.append
    )
    runtime = SimpleNamespace(
        resolver_session=lambda: nullcontext(db),
        tenant_session=lambda tenant: nullcontext(db),
    )

    def fails(*args: object) -> int:
        raise RuntimeError

    monkeypatch.setattr(seals, "seal_closed_hours", fails)
    monkeypatch.setattr(seals, "_check_due", lambda *a: True)
    monkeypatch.setattr(seals, "check", lambda *a, **k: seals.Checked(1, 0, ()))
    seals.seal_every_company(runtime, stop=threading.Event())
    assert len(saved) == 1
