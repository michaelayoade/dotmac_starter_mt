"""One restore mark per sending application. Not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import copying, poll_schedule, source_marks, tasks
from dotmac_integration.source_marks import Verdict
from dotmac_kernel.exceptions import ConflictError

_NOON = datetime(2026, 12, 27, 12, tzinfo=UTC)
_LATER = _NOON + timedelta(hours=1)
_EARLIER = _NOON - timedelta(hours=1)


class Db:
    """One application's row, or none."""

    def __init__(self, row=None):
        self.row = row

    def scalar(self, _statement):
        return self.row

    def add(self, row):
        self.row = row

    def flush(self):
        pass


def _arrived(mark: str, *, connection=None):
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=connection or uuid4(),
        event_type="app.feed.record",
        payload={"source_application": "ops", "restore": mark},
    )


def _taken(mark: str = "one") -> Db:
    db = Db()
    assert source_marks.check(db, _arrived(mark), _NOON) is Verdict.APPLY
    return db


def test_the_first_record_takes_its_mark() -> None:
    db = _taken()

    assert (db.row.mark, db.row.stopped_at) == ("one", None)


def test_a_new_connection_with_another_mark_stops() -> None:
    db, connection = _taken(), uuid4()

    record = _arrived("two", connection=connection)

    assert source_marks.check(db, record, _LATER) is Verdict.HELD
    assert (db.row.seen_mark, db.row.seen_connection) == ("two", connection)


def test_while_stopped_the_old_mark_waits_too() -> None:
    db = _taken()
    source_marks.check(db, _arrived("two"), _LATER)

    assert source_marks.check(db, _arrived("one"), _LATER) is Verdict.HELD


def test_a_mark_that_disappears_stops() -> None:
    assert source_marks.check(_taken(), _arrived(""), _LATER) is Verdict.HELD


def test_another_mark_received_before_is_older() -> None:
    assert source_marks.check(_taken(), _arrived("zero"), _EARLIER) is Verdict.OLDER


def test_the_same_again_is_applied() -> None:
    assert source_marks.check(_taken(), _arrived("one"), _LATER) is Verdict.APPLY


def test_confirmed_before_the_mark_is_known_takes_the_next() -> None:
    db = _taken()
    db.row.mark, db.row.mark_since = None, _NOON
    db.row.left_mark = "one"

    assert source_marks.check(db, _arrived("one"), _EARLIER) is Verdict.OLDER
    assert source_marks.check(db, _arrived("two"), _LATER) is Verdict.APPLY
    assert db.row.mark == "two"


def test_a_callback_is_not_held() -> None:
    record = _arrived("two")
    record.event_type = "payment.received"

    assert source_marks.check(_taken(), record, _LATER) is Verdict.APPLY


def _on(connection: object = None, state: str = "enabled") -> SimpleNamespace:
    return SimpleNamespace(id=connection or uuid4(), state=state)


def _pressed(monkeypatch: pytest.MonkeyPatch, lists: tuple = ()) -> dict:
    """``confirm`` with its neighbours stood in: what was read again, resumed."""
    did: dict = {"read": [], "resumed": []}
    found = [
        (_on(), name, SimpleNamespace(id=name, paused_code=code))
        for name, code in lists
    ]
    monkeypatch.setattr(source_marks, "_lists", lambda *_: found)
    monkeypatch.setattr(source_marks, "record_operation", lambda *_, **__: None)
    monkeypatch.setattr(
        copying, "read_again", lambda _db, _i, flow, **_: did["read"].append(flow)
    )
    monkeypatch.setattr(
        poll_schedule,
        "resume_flow",
        lambda _db, *, checkpoint_id, **_: did["resumed"].append(checkpoint_id),
    )
    return did


def _confirm(db: Db, connection: object, seen: str | None = None) -> None:
    source_marks.confirm(
        db,
        uuid4(),
        "ops",
        connection_id=connection,
        actor_party_id=uuid4(),
        seen=source_marks.waiting_for(db, uuid4(), "ops") if seen is None else seen,
    )


def test_another_connections_page_has_no_press(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1086: a test copy beside the real one is never taken in from the real page
    _pressed(monkeypatch)
    db, copy, real = _taken(), uuid4(), uuid4()
    source_marks.check(db, _arrived("two", connection=copy), _LATER)

    assert source_marks.shown(db, uuid4(), "ops", real) == "elsewhere"
    with pytest.raises(ConflictError):
        _confirm(db, real)
    assert (db.row.mark, db.row.seen_mark) == ("one", "two")


def test_the_page_of_that_connection_confirms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pressed(monkeypatch)
    db, new = _taken(), uuid4()
    source_marks.check(db, _arrived("two", connection=new), _LATER)

    assert source_marks.shown(db, uuid4(), "ops", new) == "confirm"
    _confirm(db, new)

    assert (db.row.mark, db.row.left_mark, db.row.stopped_at) == ("two", "one", None)


class Held(Db):
    def refresh(self, _row: object) -> None:
        pass


def _lists_of(
    monkeypatch: pytest.MonkeyPatch, *connections: SimpleNamespace
) -> tuple[dict, list]:
    """One list per connection, paused by its connector; resuming clears it."""
    did = _pressed(monkeypatch)
    found = [
        (held, name, SimpleNamespace(id=name, paused_code=source_marks.RESTORED))
        for name, held in enumerate(connections)
    ]
    monkeypatch.setattr(source_marks, "_lists", lambda *_: found)

    def resume(_db: object, *, checkpoint_id: int, **_: object) -> None:
        found[checkpoint_id][2].paused_code = None
        did["resumed"].append(checkpoint_id)

    monkeypatch.setattr(poll_schedule, "resume_flow", resume)
    return did, found


def test_one_press_reads_every_list_again(monkeypatch: pytest.MonkeyPatch) -> None:
    # D-1087: paused or not; only what the restore paused is resumed. The press
    # is made on the page of the connection whose list is paused (D-1153)
    did = _pressed(monkeypatch)
    here = _on()
    found = [
        (here, name, SimpleNamespace(id=name, paused_code=code))
        for name, code in (
            ("a", source_marks.RESTORED),
            ("b", None),
            ("c", "access_refused"),
        )
    ]
    monkeypatch.setattr(source_marks, "_lists", lambda *_: found)

    _confirm(Held(), here.id)

    assert did == {"read": ["a", "b", "c"], "resumed": ["a"]}


def test_a_second_press_drops_nothing_of_the_new_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    here = _on()
    _lists_of(monkeypatch, here)
    db = Held(_taken().row)
    _confirm(db, here.id)  # the connector held it: the next record brings the mark
    with pytest.raises(ConflictError):
        _confirm(db, here.id)

    assert (db.row.mark, db.row.left_mark) == (None, "one")
    waiting = _arrived("two")
    assert source_marks.check(db, waiting, _EARLIER) is Verdict.APPLY


def test_a_second_press_after_a_stop_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1153: what waits under the mark just taken is not left behind
    _pressed(monkeypatch)
    db, new = _taken(), uuid4()
    source_marks.check(db, _arrived("two", connection=new), _LATER)
    _confirm(db, new)
    taken = db.row.mark_since

    with pytest.raises(ConflictError):
        _confirm(db, new, "stopped:two")

    assert (db.row.mark, db.row.left_mark, db.row.mark_since) == ("two", "one", taken)
    assert source_marks.check(db, _arrived("two"), _EARLIER) is Verdict.APPLY


def test_a_press_takes_only_the_mark_that_was_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pressed(monkeypatch)
    db, new = _taken(), uuid4()
    source_marks.check(db, _arrived("three", connection=new), _LATER)

    with pytest.raises(ConflictError):
        _confirm(db, new, "stopped:two")

    assert (db.row.mark, db.row.seen_mark) == ("one", "three")


def test_a_paused_list_has_its_press_on_its_own_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine, other = _on(), uuid4()
    _lists_of(monkeypatch, mine)

    assert source_marks.shown(Db(), uuid4(), "ops", mine.id) == "confirm"
    assert source_marks.shown(Db(), uuid4(), "ops", other) == "elsewhere"
    with pytest.raises(ConflictError):
        _confirm(Held(_taken().row), other)


def test_a_connection_that_is_off_is_read_again_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    here, off = _on(), _on(state="disabled")
    did, _ = _lists_of(monkeypatch, here, off)

    _confirm(Held(), here.id)

    assert did == {"read": [0, 1], "resumed": [0, 1]}


def test_the_mark_taken_meanwhile_is_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # judged again under the lock: another run took the new mark in between
    before = SimpleNamespace(
        mark=None, left_mark="one", mark_since=_NOON, stopped_at=None
    )
    after = SimpleNamespace(
        mark="two", left_mark="one", mark_since=_NOON, stopped_at=None
    )
    monkeypatch.setattr(
        source_marks, "of", lambda *_, lock=False: after if lock else before
    )

    assert source_marks.check(Db(), _arrived("two"), _LATER) is Verdict.APPLY
    assert after.stopped_at is None


@pytest.mark.parametrize(("version", "moved"), [(4, False), (5, True)])
def test_a_read_that_began_before_the_press_is_not_counted(
    version: int, moved: bool
) -> None:
    held = SimpleNamespace(version=version)
    db = SimpleNamespace(get=lambda *_, **__: held)
    prepared = SimpleNamespace(checkpoint_id=uuid4(), expected_version=4)

    assert tasks._moved(db, uuid4(), prepared) is moved


@pytest.mark.parametrize(
    ("state", "kept"), [("enabled", True), ("disabled", False), (None, False)]
)
def test_the_stop_follows_the_connections_own_state(
    state: str | None, kept: bool
) -> None:
    # D-1088: held by somebody else for a moment is still on
    row = SimpleNamespace(
        application="ops", stopped_at=_NOON, seen_mark="two", seen_connection=uuid4()
    )
    db = SimpleNamespace(scalars=lambda _: [row], scalar=lambda _: state)

    assert source_marks.stopped(db, uuid4()) == ({"ops"} if kept else set())
    assert (row.stopped_at is not None) is kept


def test_the_confirmation_can_be_written_down() -> None:
    # D-1125: an undeclared action refuses the save, so the press always failed
    from dotmac_integration.manifest import module

    assert "integration.source.confirmed" in module.audit_actions


def test_compared_and_ready_answers_one_confirmed_restore(monkeypatch) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_integration import local, source_marks
    from dotmac_kernel.exceptions import ConflictError

    connection = SimpleNamespace(id=uuid4(), name="Sub")
    flow = SimpleNamespace(code="daily_totals", resource="daily-totals")
    on, read = {connection.id}, {connection.id}
    monkeypatch.setattr(source_marks, "_lists", lambda *a: [(connection, flow, None)])
    monkeypatch.setattr(local, "connections_of", lambda *a: on)
    monkeypatch.setattr(local, "connections_of_application", lambda *a: on)
    monkeypatch.setattr(local, "read_connections", lambda *a, **k: read)
    row = SimpleNamespace(
        confirmed_at=datetime(2026, 3, 12, tzinfo=UTC),
        compared_at=None,
        compared_by=None,
    )
    said: list = []
    monkeypatch.setattr(source_marks, "of", lambda *a, **k: row)
    monkeypatch.setattr(
        source_marks, "record_operation", lambda db, **k: said.append(k["action"])
    )
    tenant, person = uuid4(), uuid4()
    seen = source_marks.compared_wait(None, tenant, "sub")
    assert seen and source_marks.recovering(None, tenant, "sub")
    with pytest.raises(ConflictError):  # confirmed again since the page
        source_marks.compared(
            None, tenant, "sub", actor_party_id=person, seen="earlier"
        )
    read = set()  # the list is not read to its end
    with pytest.raises(ConflictError, match="daily-totals of Sub"):
        source_marks.compared(None, tenant, "sub", actor_party_id=person, seen=seen)
    on = set()  # and with no connection on
    with pytest.raises(ConflictError, match="no connection reads it"):
        source_marks.compared(None, tenant, "sub", actor_party_id=person, seen=seen)
    assert row.compared_at is None and not said
    on, read = {connection.id}, {connection.id}
    source_marks.compared(None, tenant, "sub", actor_party_id=person, seen=seen)
    assert row.compared_by == person and said == ["source.compared"]
    assert not source_marks.recovering(None, tenant, "sub")
    with pytest.raises(ConflictError):  # nothing waits any more
        source_marks.compared(None, tenant, "sub", actor_party_id=person, seen=seen)
    row.confirmed_at = datetime(2030, 1, 1, tzinfo=UTC)
    assert source_marks.recovering(None, tenant, "sub")
