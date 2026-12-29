"""The one place a write of a record is judged against what its definition
says: what may never be changed or deleted.

It only lists. Nothing is refused yet (:data:`REFUSED` is empty):
:func:`listed` gives what would be, with the place in the code that wrote. A
further rule (needed fields) is one more function in :data:`CHECKS`, or in
:data:`AT_END` when it needs every row of the save. Each check says for itself
what it skips: writes made inside an action are given to all of them. A check
moves to :data:`REFUSED` once a full run lists nothing for it.

Seen: rows saved or deleted through the ORM, and ORM ``update()`` and
``delete()`` statements, of every mapped table. Not seen: ORM ``insert()``
statements, ``bulk_save_objects``, ``bulk_insert_mappings``, Core and ``text()``
statements, database functions, and what the database's own cascades remove
(those are listed from the keys when the parent is deleted).
`scripts/unseen_writes.py` lists where such writes are.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Mapper, ORMExecuteState, Session

from dotmac_kernel.exceptions import ConflictError

__all__ = [
    "AT_END",
    "CHECKS",
    "Listed",
    "REFUSED",
    "RecordClosed",
    "Write",
    "by_bin",
    "keeping",
    "listed",
    "never_deleted",
    "refusals",
]

_log = logging.getLogger(__name__)
INSERT: Final = "insert"
CHANGE: Final = "change"
DELETE: Final = "delete"
_TECHNICAL: Final = frozenset({"updated_at"})
_MOST: Final = 2000


@dataclass(frozen=True)
class Write:
    """One row about to be written, or one statement (``row`` is ``None``)."""

    table: sa.Table
    operation: str
    #: The columns that change, or are given on an insert; empty for a delete.
    columns: frozenset[str] = frozenset()
    #: The row as it was. A column that isn't known is left out, never ``None``.
    #: ``None`` for an insert or a statement.
    row: Mapping[str, Any] | None = None
    connection: Any = None
    #: The values as they will be, as far as the code gave them (not what the
    #: database fills in). ``None`` for a delete or a statement.
    new: Mapping[str, Any] | None = None
    #: The object written, ``None`` for a statement. At the end of the save it
    #: has its id, its defaults and what other listeners filled in.
    target: Any = None


@dataclass(frozen=True)
class Listed:
    table: str
    operation: str
    reason: str
    #: ``file:line`` of the code that wrote.
    place: str


#: Tables that are evidence and have no definition: nothing deletes their rows.
_NEVER: dict[str, str] = {
    "audit_events": "the history",
    "domain_setting_history": "the history of settings",
    "audit_seals": "the seals of the history",
    "audit_seal_checks": "what the checks of the seals found",
}
_listed: dict[Listed, int] = {}
_BIN: ContextVar[bool] = ContextVar("dotmac_by_bin", default=False)
_KEEPING: ContextVar[str] = ContextVar("dotmac_keeping", default="")


def never_deleted(table: str, why: str) -> None:
    """Say of a table without a definition that its rows are evidence."""
    _NEVER[table] = why


@contextmanager
def by_bin() -> Iterator[None]:
    """For the recycle bin while it removes."""
    token = _BIN.set(True)
    try:
        yield
    finally:
        _BIN.reset(token)


@contextmanager
def keeping(name: str) -> Iterator[None]:
    """A named keeping job, for what a keeping period lets go. It opens what
    goes to the bin or has no answer, never what is kept."""
    token = _KEEPING.set(name)
    try:
        yield
    finally:
        _KEEPING.reset(token)


def listed() -> dict[Listed, int]:
    """What would have been refused since the process started, and how often."""
    return dict(_listed)


def _kind(table: sa.Table) -> Any:
    from dotmac_kernel.doctype import kind_of

    return kind_of(table)


def kept_because(table: sa.Table) -> str:
    """Why rows of ``table`` are never removed; empty when nothing says so."""
    if table.name in _NEVER:
        return _NEVER[table.name]
    kind = _kind(table)
    if kind is None:
        return ""
    if fixed := getattr(kind, "fixed", ""):
        return str(fixed)
    ends = getattr(kind, "ends", "")
    if hasattr(ends, "when"):  # removed_only: the command judges the condition
        return ""
    if isinstance(ends, str):
        return f"ended by {ends}" if ends.isidentifier() else ""
    return str(getattr(ends, "why", "kept"))


def _fixed(write: Write) -> str:
    kind = _kind(write.table)
    fixed = getattr(kind, "fixed", "")
    if write.operation != CHANGE or not fixed or not write.columns - _TECHNICAL:
        return ""
    return f"never changed: {fixed}"


def _closed(write: Write) -> str:
    """Fields changed after the first status that the steps don't leave open.
    An action's own writes are its command's and are not judged."""
    from dotmac_kernel.audit_record import _STEPS_OPEN

    kind = _kind(write.table)
    if write.operation != CHANGE or kind is None or write.row is None:
        return ""
    life = kind.lifecycle
    if not life.actions or write.table in _STEPS_OPEN.get()[0]:
        return ""
    if life.column not in write.row:
        return ""
    status = str(write.row.get(life.column))
    closed = sorted(
        name
        for name in write.columns - _TECHNICAL - {life.column}
        if not life.is_open(name, status)
    )
    return f"closed in {status}: {', '.join(closed)}" if closed else ""


def _line_of_an_open_record(write: Write, kind: Any) -> str:
    column = write.table.columns[kind.parent]
    key = next(iter(column.foreign_keys), None)
    if key is None or write.row is None or write.row.get(kind.parent) is None:
        return "a line: its record can't be read"
    parent = key.column.table
    above = _kind(parent)
    if above is None or not above.lifecycle.actions:
        return ""
    status = write.connection.execute(
        sa.select(parent.columns[above.lifecycle.column]).where(
            key.column == write.row[kind.parent]
        )
    ).scalar()
    if status is None or above.lifecycle.lines_open(kind.code, str(status)):
        return ""
    return f"a line of a record closed in {status}"


def _ends(write: Write) -> str:
    """Deleted only by the bin, as a line of an open record, or by a keeping
    job."""
    if write.operation != DELETE:
        return ""
    if why := kept_because(write.table):
        return f"never removed: {why}"
    kind = _kind(write.table)
    if kind is None or _BIN.get() or _KEEPING.get():
        return ""
    if hasattr(getattr(kind, "ends", ""), "when"):
        return ""
    if getattr(kind, "ends", ""):
        return "removed outside the recycle bin"
    if kind.parent:
        return _line_of_an_open_record(write, kind)
    life = kind.lifecycle
    if life.actions and write.row is not None:
        if life.column not in write.row:
            return ""
        if str(write.row.get(life.column)) == life.start:
            return "removed outside the recycle bin"
        return "a record past its first status ends by an action"
    return "how it ends is not said"


def _takes_kept_rows(write: Write) -> str:
    """A delete the database itself would carry on into kept rows."""
    if write.operation != DELETE:
        return ""
    taken = sorted(
        table.fullname
        for table in write.table.metadata.tables.values()
        if any(
            (key.ondelete or "").upper() == "CASCADE"
            and key.referred_table is write.table
            for key in table.foreign_key_constraints
        )
        and kept_because(table)
    )
    return f"the database removes kept rows too: {', '.join(taken)}" if taken else ""


class RecordClosed(ConflictError):
    """A line was about to be written on a record that takes none."""


def _closed_lines(write: Write) -> str:
    """A numbered line of a record past its first status is not added or
    removed, and what a person enters on it is not changed, unless the record's
    kind keeps ``lines:<kind>`` open. What a form never writes (progress, marks)
    is not held. Writes of the record's own command or action pass; so does a
    change made by a command declared to write the lines themselves; so do the
    bin and keeping jobs."""
    from dotmac_kernel.audit_record import _ACTING, _STEPS_OPEN
    from dotmac_kernel.datasets import Use
    from dotmac_kernel.doctype import field_of

    kind = _kind(write.table)
    if kind is None or not (kind.numbered and kind.parent) or write.connection is None:
        return ""
    if _BIN.get() or _KEEPING.get():
        return ""
    link = write.table.columns[kind.parent]
    key = next(iter(link.foreign_keys), None)
    if key is None:
        return ""
    parent = key.column.table
    above = _kind(parent)
    if above is None or not above.lifecycle.actions:
        return ""
    writes, opens = _STEPS_OPEN.get()
    if parent in writes or parent in opens:
        return ""
    if any(held is parent for held, _, _ in _ACTING.get()):
        return ""
    if write.operation == CHANGE:
        entered = {
            column.name
            for column in write.table.columns
            if (said := field_of(column))
            and said.uses is not None
            and said.uses & Use.FORM
        }
        if write.table in writes or not write.columns & (entered | {kind.parent}):
            return ""
    records = {
        values.get(kind.parent)
        for values in (write.row, write.new)
        if values is not None
    } - {None}
    for record in records:
        status = write.connection.execute(
            sa.select(parent.columns[above.lifecycle.column]).where(
                key.column == record
            )
        ).scalar()
        if status is not None and not above.lifecycle.lines_open(
            kind.code, str(getattr(status, "value", status))
        ):
            return f"a line of a record closed in {status}"
    return ""


#: Each says why a write is refused, or "": asked first, and raised. Empty
#: until a full run lists nothing for the check that would move here.
REFUSED: list[Callable[[Write], str]] = []


def _by_command(write: Write) -> str:
    from dotmac_kernel.command_guard import command_declares

    if getattr(_kind(write.table), "written_by", "") != "command":
        return ""
    if write.operation == DELETE and (_BIN.get() or _KEEPING.get()):
        return ""
    if command_declares(write.table.schema, write.table.name):
        return ""
    return "written outside a command that declares it"


#: Each says why a write would be refused, or "".
CHECKS: list[Callable[[Write], str]] = [
    _fixed,
    _closed,
    _ends,
    _takes_kept_rows,
    _closed_lines,
    _by_command,
]


#: Asked once before the save is committed, with the writes of all its flushes
#: (not those of a savepoint that was undone); each answer is the write it is
#: about and why.
AT_END: list[Callable[[Session, list[Write]], list[tuple[Write, str]]]] = []
_SAVE: Final = "dotmac_writes"


def refusals(write: Write) -> list[str]:
    return [why for check in CHECKS if (why := check(write))]


def _place() -> str:
    frame: Any = sys._getframe(1)
    while frame is not None:
        name = frame.f_code.co_filename
        if name != __file__ and "sqlalchemy" not in name:
            return f"{name}:{frame.f_lineno}"
        frame = frame.f_back
    return "?"


def _note(write: Write, reason: str) -> None:
    found = Listed(write.table.fullname, write.operation, reason, _place())
    if found not in _listed:
        if len(_listed) >= _MOST:
            return
        _log.warning(
            "would refuse %s of %s (%s) at %s",
            found.operation,
            found.table,
            found.reason,
            found.place,
        )
    _listed[found] = _listed.get(found, 0) + 1


def _unjudged(what: str, exc: Exception) -> None:
    """A fault in a check never breaks a write while it only lists."""
    _log.warning("%s could not be judged: %s", what, type(exc).__name__)


def _judge(write: Write) -> None:
    try:
        for reason in refusals(write):
            _note(write, reason)
    except Exception as exc:
        _unjudged(f"a write of {write.table.fullname}", exc)


def _row_write(
    operation: str, mapper: Mapper[Any], connection: Any, target: Any
) -> None:
    state: Any = sa.inspect(target)
    session = state.session
    changed: set[str] = set()
    row: dict[str, Any] = {}
    new: dict[str, Any] = {}
    for attribute in mapper.column_attrs:
        name = attribute.columns[0].name
        history = state.attrs[attribute.key].history
        if history.deleted:
            row[name] = history.deleted[0]
        elif attribute.key in state.dict and operation != INSERT:
            row[name] = state.dict[attribute.key]
        if attribute.key in state.dict:
            new[name] = state.dict[attribute.key]
        if operation != DELETE and history.has_changes():
            changed.add(name)
    for table in mapper.tables:
        if not isinstance(table, sa.Table):
            continue
        was, fields = dict(row), set(changed)
        if operation != INSERT and _incomplete(mapper, table, state, was):
            stored = _stored(mapper, table, state, connection)
            was.update(stored)
            fields = {
                name
                for name in fields
                if name not in stored or name not in new or stored[name] != new[name]
            }
        if operation == CHANGE and not fields:
            continue
        write = Write(
            table,
            operation,
            frozenset(fields),
            None if operation == INSERT else was,
            connection,
            None if operation == DELETE else new,
            target,
        )
        for check in REFUSED:
            if why := check(write):
                raise RecordClosed(
                    f"The record takes no change to its lines: {why}.",
                    code="not_open",
                )
        _judge(write)
        if AT_END and session is not None:
            made_in = session.get_nested_transaction() or session.get_transaction()
            session.info.setdefault(_SAVE, []).append((made_in, write))


def _incomplete(
    mapper: Mapper[Any], table: sa.Table, state: Any, row: Mapping[str, Any]
) -> bool:
    """Whether a value the checks may read isn't at hand (an expired row)."""
    try:
        wanted = _kind(table) is not None or bool(AT_END)
    except Exception:
        return False
    return wanted and any(
        column.name not in row
        for attribute in mapper.column_attrs
        for column in attribute.columns[:1]
        if column.table is table
    )


def _stored(
    mapper: Mapper[Any], table: sa.Table, state: Any, connection: Any
) -> dict[str, Any]:
    """The row as the database still has it, read once by its id."""
    if state.identity is None:
        return {}
    where = [
        column == value
        for column, value in zip(mapper.primary_key, state.identity, strict=True)
        if column.table is table
    ]
    if not where:
        return {}
    try:
        found = connection.execute(sa.select(table).where(*where)).mappings().first()
    except Exception as exc:
        _unjudged(f"the stored row of {table.fullname}", exc)
        return {}
    return dict(found or {})


def _before_insert(mapper: Mapper[Any], connection: Any, target: Any) -> None:
    _row_write(INSERT, mapper, connection, target)


def _before_commit(session: Session) -> None:
    """The end of the save. Also fired for a savepoint, and before the last
    flush."""
    if not AT_END or session.in_nested_transaction():
        return
    session.flush()
    writes = [write for _, write in session.info.pop(_SAVE, ())]
    for check in AT_END if writes else ():
        try:
            for write, reason in check(session, writes):
                _note(write, reason)
        except Exception as exc:
            _unjudged("a save", exc)


def _undone(session: Session, rolled_back: Any) -> None:
    """A savepoint that is undone takes only its own writes with it."""

    def inside(made_in: Any) -> bool:
        while made_in is not None:
            if made_in is rolled_back:
                return True
            made_in = made_in.parent
        return False

    if held := session.info.get(_SAVE):
        session.info[_SAVE] = [item for item in held if not inside(item[0])]


def _over(session: Session, transaction: Any) -> None:
    if transaction.parent is None:
        session.info.pop(_SAVE, None)


def _before_update(mapper: Mapper[Any], connection: Any, target: Any) -> None:
    _row_write(CHANGE, mapper, connection, target)


def _before_delete(mapper: Mapper[Any], connection: Any, target: Any) -> None:
    _row_write(DELETE, mapper, connection, target)


def _statement(state: ORMExecuteState) -> None:
    if not (state.is_update or state.is_delete) or not state.is_orm_statement:
        return
    mapper = state.bind_mapper
    if mapper is None or not isinstance(mapper.local_table, sa.Table):
        return
    changed = getattr(state.statement, "_values", None) or {}
    columns = frozenset(str(getattr(key, "key", key)) for key in changed)
    operation = DELETE if state.is_delete else CHANGE
    _judge(Write(mapper.local_table, operation, columns))


def listen() -> None:
    """Called where the first definition is made."""
    for target, name, listener in (
        (Mapper, "before_insert", _before_insert),
        (Mapper, "before_update", _before_update),
        (Mapper, "before_delete", _before_delete),
        (Session, "do_orm_execute", _statement),
        (Session, "before_commit", _before_commit),
        (Session, "after_soft_rollback", _undone),
        (Session, "after_transaction_end", _over),
    ):
        if not event.contains(target, name, listener):
            event.listen(target, name, listener)
