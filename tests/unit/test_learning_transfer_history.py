"""How the academy transfer writes a row: a recorded table through the model,
who it is said; any other by its statement. Written new, not run. The whole
transfer needs PostgreSQL (tests/test_learning_transfer.py)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar
from uuid import uuid4

import pytest
from dotmac_learning import transfer
from dotmac_learning.curriculum_models import Chapter


def _scope(written: list[object]) -> SimpleNamespace:
    return SimpleNamespace(
        connection=object(),
        check=lambda: None,
        execute=lambda statement, parameters: written.append(statement),
    )


class _Session:
    made: ClassVar[list[_Session]] = []

    def __init__(self, **given: object) -> None:
        self.given, self.info, self.rows = given, {}, []
        self.flushed = False
        _Session.made.append(self)

    def add(self, row: object) -> None:
        self.rows.append(row)

    def flush(self) -> None:
        self.flushed = True

    def close(self) -> None:
        pass


def test_a_recorded_table_is_written_through_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[dict[str, object]] = []
    monkeypatch.setattr(_Session, "made", [])
    monkeypatch.setattr(transfer, "Session", _Session)
    monkeypatch.setattr(transfer, "set_audit_actor", lambda db, **who: said.append(who))
    written: list[object] = []
    key = uuid4()
    transfer._insert(_scope(written), "chapters", "statement", {"id": key})
    (session,) = _Session.made
    (row,) = session.rows
    assert isinstance(row, Chapter) and row.id == key and session.flushed
    assert said == [{"actor_type": "system", "actor_label": transfer.TRANSFER_ACTOR}]
    assert session.given["join_transaction_mode"] == "rollback_only"
    assert written == []


def test_a_table_without_history_takes_the_statement() -> None:
    written: list[object] = []
    transfer._insert(_scope(written), "chapter_reads", "statement", {})
    assert written == ["statement"]


@pytest.mark.parametrize(
    "name",
    (
        "activities",
        "certificates",
        "chapters",
        "class_sessions",
        "cohorts",
        "courses",
        "tracks",
    ),
)
def test_every_recorded_table_has_its_model(name: str) -> None:
    assert transfer.declaration_of(transfer._MODELS[name].__table__).record
