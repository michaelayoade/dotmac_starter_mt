"""The preview's promises, each with the fault that would break it planted."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_kernel import action_preview, audit_columns, record_actions
from dotmac_kernel.commands import DONE, REPEAT, Key
from dotmac_kernel.modules import ModuleRegistryError
from dotmac_kernel.preview_guard import OutsideWrite, nothing_leaves, refuse_outside


class _Held:
    def __init__(self) -> None:
        self.saved: bool | None = None

    @property
    def is_active(self) -> bool:
        return self.saved is None

    def commit(self) -> None:
        self.saved = True

    def rollback(self) -> None:
        self.saved = False


class _Db:
    def __init__(self) -> None:
        self.lines: list[Any] = []
        self.held: list[_Held] = []

    def begin_nested(self) -> _Held:
        self.held.append(_Held())
        return self.held[-1]

    def flush(self) -> None:
        pass

    def connection(self) -> object:
        return self

    def scalar(self, _statement: object) -> datetime:
        return _AT

    def scalars(self, _statement: object) -> list[Any]:
        return list(self.lines)


_AT = datetime(2030, 1, 1, tzinfo=UTC)


class _Events:
    """Stands for the connection's statement events."""

    def __init__(self) -> None:
        self.watch: Any = None

    def listen(self, _on: object, _name: str, watch: Any) -> None:
        self.watch = watch

    def remove(self, *_: object) -> None:
        pass


def _line(value: str, *, table: str = "mod_payroll.secret_things") -> Any:
    return SimpleNamespace(
        id=uuid.uuid4(),
        entity_type=table,
        entity_id=str(uuid.uuid4()),
        action="record.changed",
        details={"changes": [{"field": "amount", "new": value}]},
    )


def _ctx() -> Any:
    return SimpleNamespace(
        db=_Db(),
        tenant_id=uuid.uuid4(),
        actor_id=str(uuid.uuid4()),
        audience="staff",
        now=_AT,
    )


def _run(
    ctx: Any,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    outcome: str = DONE,
    inside: Any = None,
    writes: bool = True,
) -> Any:
    line = _line(value)
    line.entity_id = "same"

    def carried(*_: Any, **__: Any) -> Any:
        if inside is not None:
            inside()
        if writes:
            ctx.db.lines.append(line)
        return SimpleNamespace(outcome=outcome)

    monkeypatch.setattr(action_preview, "carry_out", carried)
    monkeypatch.setattr(action_preview, "event", _Events())
    monkeypatch.setattr(action_preview, "_sent", lambda _: [])
    monkeypatch.setattr(action_preview, "previewable", lambda *_: True)
    monkeypatch.setattr(action_preview, "purpose_key", lambda _: b"k")
    return action_preview.run_shown(
        ctx, object, "post", uuid.UUID(int=1), key=Key("form", "1")
    )


def _shown(ctx: Any, monkeypatch: pytest.MonkeyPatch, value: str) -> Any:
    with action_preview.asking(""), pytest.raises(action_preview.PreviewAsked) as seen:
        _run(ctx, monkeypatch, value)
    return seen.value


def test_a_preview_saves_nothing_and_names_nothing_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    asked = _shown(ctx, monkeypatch, "5")
    assert ctx.db.held[-1].saved is False
    assert asked.preview.changes == ()
    assert asked.preview.others == (("payroll", 1),)


def test_the_same_outcome_is_saved_and_another_one_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    seal = _shown(ctx, monkeypatch, "5").preview.seal
    ctx.db.lines.clear()
    with action_preview.asking(seal):
        _run(ctx, monkeypatch, "5")
    assert ctx.db.held[-1].saved is True
    ctx.db.lines.clear()
    with (
        action_preview.asking(seal),
        pytest.raises(action_preview.PreviewAsked) as seen,
    ):
        _run(ctx, monkeypatch, "6")
    assert ctx.db.held[-1].saved is False and seen.value.differs


def test_a_repeat_is_answered_and_not_previewed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    with action_preview.asking("stale"):
        answer = _run(ctx, monkeypatch, "5", outcome=REPEAT, writes=False)
    assert answer.outcome == REPEAT
    assert ctx.db.held[-1].saved is False


def test_without_a_matching_seal_nothing_is_saved_whatever_is_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a command that answers "already done" and writes all the same."""
    ctx = _ctx()
    for seal in ("", "stale"):
        ctx.db.lines.clear()
        with action_preview.asking(seal), pytest.raises(action_preview.PreviewAsked):
            _run(ctx, monkeypatch, "5", outcome=REPEAT)
        assert ctx.db.held[-1].saved is False


def test_what_the_command_starts_itself_is_not_asked_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _ctx()
    inner: list[object] = []
    _shown_with = lambda: inner.append(action_preview._ASKED.get())  # noqa: E731
    with action_preview.asking(""), pytest.raises(action_preview.PreviewAsked):
        _run(ctx, monkeypatch, "5", inside=_shown_with)
    assert inner == [None]


@pytest.mark.parametrize("name", ["account_number", "worked_out"])
def test_a_value_the_person_never_sees_is_in_the_seal(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Planted: a private or database-worked value changes between the preview
    and the answer."""
    table = sa.Table(
        "things",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(name, sa.String),
        sa.Column("at", sa.DateTime(timezone=True)),
        schema="mod_zz",
    )
    monkeypatch.setattr(
        action_preview,
        "Base",
        SimpleNamespace(metadata=SimpleNamespace(tables={"mod_zz.things": table})),
    )
    monkeypatch.setattr(action_preview, "purpose_key", lambda _: b"k")
    monkeypatch.setattr(action_preview, "kinds_by_table", dict)
    stored = {name: "one", "at": _AT}
    ctx = _ctx()
    ctx.db.execute = lambda _: SimpleNamespace(
        one_or_none=lambda: SimpleNamespace(
            _mapping={table.c[key]: value for key, value in stored.items()}
        )
    )
    line = _line("", table="mod_zz.things")
    line.details = {"changes": [{"field": name}, {"field": "at"}]}

    def seal() -> str:
        return action_preview.describe(ctx, "x", [line]).seal

    first = seal()
    assert seal() == first
    stored[name] = "two"
    assert seal() != first
    stored[name] = "one"
    stored["at"] = _AT + timedelta(seconds=5)  # the time of another run
    assert seal() == first
    stored["at"] = _AT + timedelta(days=14)
    assert seal() != first


def test_the_kernels_own_rows_are_counted_and_sealed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a message put in the outbox, a session closed."""
    events = _Events()
    monkeypatch.setattr(action_preview, "event", events)
    monkeypatch.setattr(action_preview, "purpose_key", lambda _: b"k")
    with action_preview._watched(object()) as (found, kernel):
        for statement in (
            "INSERT INTO outbox_events (id) VALUES (1)",
            "DELETE FROM sessions",
            "INSERT INTO audit_events (id) VALUES (1)",
        ):
            events.watch(None, SimpleNamespace(rowcount=1), statement, {}, None, False)
    assert found == [] and kernel == {"outbox_events": 1, "sessions": 1}
    ctx = _ctx()
    with_rows = action_preview.describe(ctx, "x", [], kernel=kernel)
    assert (with_rows.messages, with_rows.other) == (1, 1)
    assert with_rows.seal != action_preview.describe(ctx, "x", []).seal


def test_a_copy_of_an_audited_table_is_accepted_and_of_another_refused() -> None:
    metadata = sa.MetaData()
    source = type("S", (), {"__table__": sa.Table("s", metadata, schema="mod_zz")})
    copy = type("C", (), {"__table__": sa.Table("c", metadata, schema="mod_zz")})
    audit_columns.copy_of(source)(copy)
    try:
        assert not audit_columns.audit_covers(copy.__table__)
        with pytest.raises(audit_columns.AuditColumnsError):
            audit_columns.check_copies()
    finally:
        audit_columns._COPIES.remove(copy.__table__)


def test_nothing_leaves_while_previewed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Planted: a command that writes a file or calls out."""
    ctx = _ctx()

    def swallowed() -> None:
        with pytest.raises(OutsideWrite):  # as a follow-up does
            refuse_outside("file storage")

    with action_preview.asking(""), pytest.raises(action_preview.PreviewRefused):
        _run(ctx, monkeypatch, "5", inside=swallowed)
    assert ctx.db.held[-1].saved is False
    refuse_outside("file storage")  # outside a preview nothing is held
    with nothing_leaves(), pytest.raises(OutsideWrite):
        refuse_outside("a connector")


def test_a_command_that_writes_outside_cannot_claim_a_preview() -> None:
    with pytest.raises(ModuleRegistryError):
        record_actions.carried_by(
            object, "post", lambda *a, **k: None, previews=True, outside=True
        )


@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("UPDATE mod_zz.unrecorded SET x = 1", "mod_zz.unrecorded"),
        ("INSERT INTO mod_numbering.allocations (id) VALUES (1)", "a number"),
    ],
)
def test_a_write_the_seal_cannot_know_of_refuses_the_preview(
    monkeypatch: pytest.MonkeyPatch, statement: str, named: str
) -> None:
    """Planted: a table without an audit, and a number no field says it takes."""
    events = _Events()
    monkeypatch.setattr(action_preview, "event", events)
    with action_preview._watched(object()) as (found, _):
        events.watch(None, None, statement, {}, None, False)
    assert len(found) == 1 and named in found[0]


def test_the_start_check_follows_what_a_command_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a previewed command that writes a table without an audit, and a
    module's own command, which says nothing here."""
    metadata = sa.MetaData()
    written = sa.Table("unsaid", metadata, schema="mod_zz")
    model = type("M", (), {"__table__": sa.Table("m", metadata, schema="mod_zz")})
    monkeypatch.setattr(
        action_preview,
        "previewed_actions",
        lambda: ((model, "post", (), False), (model, "own", (), False)),
    )
    monkeypatch.setattr(action_preview, "kind_of", lambda _: SimpleNamespace(code="m"))
    monkeypatch.setattr(action_preview, "ledger_writes", lambda: ())
    monkeypatch.setattr(
        action_preview,
        "tables_written",
        lambda _m, code: (written,) if code == "post" else None,
    )
    assert action_preview.unaudited_previews() == (
        "mod_zz.unsaid: m.post",
        "m.own: not checked",
    )


def test_rows_that_move_by_themselves_are_not_compared() -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_kernel.action_preview import worked_seal
    from dotmac_kernel.lists import Worked

    ctx = SimpleNamespace(tenant_id=uuid4(), actor_id="a")

    def seal(number: str, **how: bool) -> str:
        found = Worked(("", "Number"), (("Current", number),), **how)
        return worked_seal(ctx, "advance", "invoice", {"next": "9"}, found)

    assert seal("A-1") != seal("A-2")
    assert seal("A-1", compared=False) == seal("A-2", compared=False)


def test_a_modules_own_command_says_what_it_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Paying a claim was never checked at the start, and its preview was refused:
    what it settles had no history. Silent stays unchecked."""
    metadata = sa.MetaData()
    record, settled = (
        type(name, (), {"__table__": sa.Table(name, metadata, schema="mod_zz")})
        for name in ("claim", "settled")
    )
    kind = SimpleNamespace(
        code="claim", record_actions=(SimpleNamespace(code="pay", asks=()),)
    )
    command = SimpleNamespace(writes=(record,))
    monkeypatch.setattr(record_actions, "_declared", lambda _: kind)
    monkeypatch.setattr(record_actions, "_WIRED", {("claim", "pay"): command})
    for said, tables in (
        ((), None),
        (lambda: (), None),
        ((settled,), (record.__table__, settled.__table__)),
        (lambda: (settled,), (record.__table__, settled.__table__)),
    ):
        own = record_actions._Own(lambda: None, None, True, previews=True, writes=said)
        monkeypatch.setattr(record_actions, "_OWN", {(record, "pay"): own})
        assert record_actions.tables_written(record, "pay") == tables


def test_a_modules_own_messages_are_counted_not_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The notice that somebody was paid is a message, as one of the outbox is."""
    table = sa.Table("told", sa.MetaData(), schema="mod_zz")
    audit_columns.message_rows()(type("Told", (), {"__table__": table}))
    known = SimpleNamespace(tables={"mod_zz.told": table})
    monkeypatch.setattr(action_preview, "Base", SimpleNamespace(metadata=known))
    events = _Events()
    monkeypatch.setattr(action_preview, "event", events)
    with action_preview._watched(object()) as (found, kernel):
        cursor = SimpleNamespace(rowcount=2)
        told = "INSERT INTO mod_zz.told (id) VALUES (1), (2)"
        events.watch(None, cursor, told, {}, None, False)
    assert not found and kernel == {"mod_zz.told": 2}
