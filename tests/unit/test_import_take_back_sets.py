"""Taking a load back: own lines by parent, in sets, pressed then carried out,
an outcome per row, a number of days (E81, D-1388). Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_imports import definitions, undo
from dotmac_imports.settings import UNDO_DAYS
from dotmac_imports.take_back import Judged, TakeBack
from dotmac_kernel.file_origin import from_a_file
from sqlalchemy.orm import Session

_TENANT = uuid.uuid4()
_SAVE = datetime(2026, 1, 1, 9, 0, 0)
_FINE = {
    "dry_run": False,
    "status": "completed",
    "ok_rows": 2,
    "undone": False,
    "offered": True,
}


def _lines(monkeypatch) -> tuple[Session, sa.Table, list[uuid.UUID]]:
    """A record's own lines, saved by another clock than the record's."""
    held = sa.Table(
        "zz_lines",
        sa.MetaData(),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("record_id", sa.Uuid()),
        sa.Column("copied_from_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime()),
    )
    engine = sa.create_engine("sqlite://")
    held.create(engine)
    db = Session(engine)
    records = [uuid.uuid4(), uuid.uuid4()]
    monkeypatch.setattr(
        definitions,
        "_referring",
        lambda model: [(held, held.c.record_id), (held, held.c.copied_from_id)],
    )
    return db, held, records


def _line(db: Session, held: sa.Table, record: uuid.UUID, **said: object) -> None:
    db.execute(
        held.insert().values(
            id=uuid.uuid4(),
            tenant_id=_TENANT,
            record_id=record,
            created_at=_SAVE + timedelta(seconds=1),
            **said,
        )
    )


def test_its_own_lines_do_not_hold_a_record_and_other_links_do(monkeypatch) -> None:
    db, held, (first, second) = _lines(monkeypatch)
    _line(db, held, first)
    _line(db, held, first, copied_from_id=second)
    model = SimpleNamespace(__table__=None)

    found = definitions._used(
        db,
        _TENANT,
        model,
        [first, second],
        _SAVE,
        frozenset(),
        ((held, "record_id"),),
    )

    assert found == {second: ["zz lines"]}


def test_without_being_its_lines_the_same_rows_hold_it(monkeypatch) -> None:
    db, held, (first, _) = _lines(monkeypatch)
    _line(db, held, first)
    model = SimpleNamespace(__table__=None)

    assert definitions._used_in(db, _TENANT, model, first, _SAVE, frozenset()) == [
        "zz lines"
    ]


@pytest.mark.parametrize(
    ("said", "word"),
    [({"asked": True}, "being taken back"), ({"late": True}, "passed")],
)
def test_asked_once_and_within_the_days(said, word) -> None:
    assert word in undo.refusal_of(**_FINE, **said)


@pytest.mark.parametrize(("days", "expected"), [(0, None), (90, 90)])
def test_the_days_are_a_setting_and_nought_is_no_limit(
    monkeypatch, days, expected
) -> None:
    monkeypatch.setattr(undo, "resolve_strict", lambda *a, **k: days)
    ended = datetime(2026, 1, 1, tzinfo=UTC)
    run = SimpleNamespace(tenant_id=_TENANT, completed_at=ended, created_at=ended)

    until = undo.last_moment(None, run)

    assert until == (None if expected is None else ended + timedelta(days=expected))
    assert UNDO_DAYS.default == 90


class _Db:
    def __init__(self) -> None:
        self.flushed = 0

    def flush(self) -> None:
        self.flushed += 1

    def begin_nested(self) -> SimpleNamespace:
        return SimpleNamespace(commit=lambda: None, rollback=lambda: None)


def _row(record: uuid.UUID, why: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        result={"ids": [str(record)]}, left_why=why, taken_back=None, seen=None
    )


def test_the_worker_takes_only_what_was_shown_and_says_each_row(
    monkeypatch,
) -> None:
    taken, shown_as_used = uuid.uuid4(), uuid.uuid4()
    rows = [_row(taken), _row(shown_as_used, "Already used (x).")]
    ended, marked, written = [], [], []

    def back(context, one, key, reason) -> None:
        marked.append(from_a_file())
        ended.append(one.record_id)

    kind = SimpleNamespace(take_back=TakeBack("Closed", "", lambda *a: [], back))
    run = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=_TENANT,
        undo_asked_at=_SAVE,
        undone_at=None,
        undo_reason="Wrong file",
        taken_back=None,
    )
    monkeypatch.setattr(undo, "_found", lambda *a, **k: (run, kind))
    monkeypatch.setattr(
        undo, "_context", lambda *a: SimpleNamespace(db=_Db(), run_id=run.id)
    )
    # both free now: what was not shown as free still stays
    monkeypatch.setattr(
        undo,
        "_judged",
        lambda *a: ([Judged(taken, "a"), Judged(shown_as_used, "b")], rows),
    )
    monkeypatch.setattr(undo, "write_audit_event", lambda db, **k: written.append(k))

    undo.carry_out(_Db(), SimpleNamespace(person_id=uuid.uuid4()), run_id=run.id)

    assert ended == [taken] and marked == [True]
    assert [(r.taken_back, r.left_why) for r in rows] == [
        (True, None),
        (False, "Already used (x)."),
    ]
    assert (run.taken_back, run.left_in_place) == (1, 1)
    assert written[0]["details"] == {
        "taken_back": 1,
        "left": 1,
        "reason": "Wrong file",
    }
    # each record's history says why
    assert [w["entity_id"] for w in written[1:]] == [str(taken)]
    assert written[1]["details"]["reason"] == "Wrong file"
    assert run.undo_asked_at is None


def test_nothing_asked_is_left_alone(monkeypatch) -> None:
    run = SimpleNamespace(undo_asked_at=None, undone_at=_SAVE)
    monkeypatch.setattr(undo, "_found", lambda *a, **k: (run, None))

    assert undo.carry_out(None, None, run_id=uuid.uuid4()) is None


def _run_of(left: int | None, undone: bool = True) -> SimpleNamespace:
    ended = datetime.now(UTC)
    return SimpleNamespace(
        tenant_id=_TENANT,
        dry_run=False,
        status="completed",
        ok_rows=2,
        undone_at=ended if undone else None,
        left_in_place=left,
        undo_asked_at=None,
        completed_at=ended,
        created_at=ended,
    )


@pytest.mark.parametrize(("left", "may"), [(1, True), (0, False)])
def test_pressable_again_while_something_was_left(monkeypatch, left, may) -> None:
    kind = SimpleNamespace(take_back=TakeBack("Closed", "", None, None))
    monkeypatch.setattr(undo, "_found", lambda *a, **k: (_run_of(left), kind))
    monkeypatch.setattr(undo, "resolve_strict", lambda *a, **k: 0)

    if may:
        assert undo._run(None, None, uuid.uuid4(), lock=False)[1] is kind
    else:
        with pytest.raises(undo.UndoRefused, match="already undone"):
            undo._run(None, None, uuid.uuid4(), lock=False)


def _asking(monkeypatch) -> tuple[SimpleNamespace, list[SimpleNamespace]]:
    free, used = uuid.uuid4(), uuid.uuid4()
    rows = [_row(free), _row(used)]
    run = _run_of(None, undone=False)
    monkeypatch.setattr(undo, "_run", lambda *a, **k: (run, None, None))
    monkeypatch.setattr(undo, "_context", lambda *a: None)
    judged = [Judged(free, "a"), Judged(used, "b", "Already used (x).")]
    monkeypatch.setattr(undo, "_judged", lambda *a: (judged, rows))
    return run, rows


def test_the_rest_goes_only_with_the_tick_and_a_reason(monkeypatch) -> None:
    run, rows = _asking(monkeypatch)
    person = SimpleNamespace(person_id=uuid.uuid4())

    def press(**said) -> None:
        given = {"expected": 1, "start": lambda: None, **said}
        undo.ask_undo(_Db(), person, run_id=uuid.uuid4(), **given)

    with pytest.raises(undo.UndoRefused, match="Say why"):
        press(reason="  ", rest=True)
    with pytest.raises(undo.UndoRefused, match="Tick"):
        press(reason="Wrong file")
    assert run.undo_asked_at is None
    press(reason=" Wrong file ", rest=True)

    assert run.undo_reason == "Wrong file" and run.undo_asked_at is not None
    assert rows[1].left_why == "Already used (x)."


def test_an_asking_that_is_dropped_says_why() -> None:
    run = SimpleNamespace(undo_asked_at=_SAVE, work_id=None, undo_said=None)
    db = SimpleNamespace(scalar=lambda query: run, flush=lambda: None)

    undo.drop_undo(db, _TENANT, uuid.uuid4(), why="You may no longer do it.")

    assert run.undo_asked_at is None
    assert run.undo_said == "Nothing was taken back. You may no longer do it."


def test_what_the_run_ended_earlier_holds_nothing_any_more(monkeypatch) -> None:
    db, held, (parent, child) = _lines(monkeypatch)
    _line(db, held, child, copied_from_id=parent)
    # the model's own table: a child of the same kind, ended by an earlier press
    model = SimpleNamespace(__table__=held)
    ended = frozenset(db.scalars(sa.select(held.c.id)))

    found = definitions._used(db, _TENANT, model, [parent], _SAVE, frozenset())
    assert parent in found
    assert not definitions._used(
        db, _TENANT, model, [parent], _SAVE, frozenset(), ended=ended
    )
