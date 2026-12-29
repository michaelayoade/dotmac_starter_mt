"""What the owner of an extension point says of each call it makes into an
entry (``ExtensionPoint(asks=(Ask(...),))``), kept here around the call.

A point that says nothing is left as it is. Rules not yet in ``REFUSING`` are
only listed: what happens is logged and kept in :func:`listed`, and the
register says "said, only listed"."""

from __future__ import annotations

import dataclasses
import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any, Final

from dotmac_kernel.contributions import (
    Ask,
    Check,
    ContributionError,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.exceptions import DomainError

_LOG = logging.getLogger(__name__)

#: ``write``, ``lock``, ``swallowed``, ``when``, ``flush``, ``unnamed``:
#: refused once named here. Switching on ``write`` also needs the read-only savepoint of
#: ``writes=False``.
REFUSING: Final[frozenset[str]] = frozenset()

COULD_NOT_CHECK: Final = "It could not be checked."
LEFT_OUT_ACTION: Final = "kernel.ask.left_out"

#: ``(point, call, rule)`` seen since the start, for the full run to read.
_listed: set[tuple[str, str, str]] = set()
#: What a page leaves out, said on it. A tuple, so no request shares another's.
_said: ContextVar[tuple[str, ...]] = ContextVar("dotmac_left_out", default=())
_MARKS: Final = "dotmac_ask_failed"


def listed() -> frozenset[tuple[str, str, str]]:
    return frozenset(_listed)


def left_out_said() -> tuple[str, ...]:
    """The sentences of this request's left-out entries, for the page."""
    return tuple(dict.fromkeys(_said.get()))


@contextmanager
def said_during() -> Iterator[list[str]]:
    """What is said as left out inside the block, for a file made there."""
    before = _said.get()
    _said.set(())
    said: list[str] = []
    try:
        yield said
    finally:
        said.extend(dict.fromkeys(_said.get()))
        _said.set(tuple(dict.fromkeys((*before, *said))))


def say_missing(point: str) -> tuple[str, ...]:
    """For whoever adds up what a point's givers give: say on the page what is
    not in it because its module is switched off."""
    from dotmac_kernel.contributions import missing_parts

    sentences = tuple(
        f"Without {words}: that part is switched off." for words in missing_parts(point)
    )
    _said.set(tuple(dict.fromkeys((*_said.get(), *sentences))))
    return sentences


def say(sentence: str) -> None:
    """Say on the page of this request what it does not show, and why."""
    _said.set(tuple(dict.fromkeys((*_said.get(), sentence))))


def _found(rule: str, point: str, call: str, text: str) -> None:
    if rule in REFUSING:
        raise ContributionError(f"{point}: {call}: {text}")
    if (point, call, rule) not in _listed:
        _listed.add((point, call, rule))
        _LOG.warning("point %s, call %s: %s (only listed)", point, call, text)


def _session(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[Any, Any]:
    from sqlalchemy.orm import Session

    db, tenant_id = None, None
    for value in (*args, *kwargs.values()):
        if tenant_id is None:
            tenant_id = getattr(value, "tenant_id", None)
        found = value if isinstance(value, Session) else getattr(value, "db", None)
        if db is None and isinstance(found, Session):
            db = found
    tenant_id = tenant_id or kwargs.get("tenant_id") or _second(args)
    return db, tenant_id


def _second(args: tuple[Any, ...]) -> Any:
    from uuid import UUID

    return args[1] if len(args) > 1 and isinstance(args[1], UUID) else None


def _check_when(point: str, call: str, ask: Ask, db: Any) -> None:
    from dotmac_kernel import command_guard
    from dotmac_kernel.audit_record import running_job
    from dotmac_kernel.contributions import saving

    if db is not None and (getattr(db, "_flushing", False) or saving()):
        # Leaving out needs a savepoint, which can't be made here.
        if ask.fails == "leave_out":
            raise ContributionError(
                f"{point}: {call}: called from within a save, where nothing can "
                "be undone on its own"
            )
        _found("flush", point, call, "called from within a save")
    if ask.when == "page" and command_guard.command_module() is not None:
        _found("when", point, call, "said for a page, called within a command")
    if ask.when == "job" and running_job() is None:
        _found("when", point, call, "said for a job, called outside one")


def _state(db: Any) -> tuple[int, int, int]:
    return len(db.new), len(db.deleted), sum(map(db.is_modified, db.dirty))


@contextmanager
def _watching(point: str, call: str, ask: Ask, db: Any) -> Iterator[None]:
    """A call said to write nothing is watched for a write and, unless it says
    ``locks``, for a row lock."""
    if db is None or ask.writes is True:
        yield
        return
    from sqlalchemy import event

    from dotmac_kernel.audit_record import _writes

    def watch(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if _writes(statement):
            _found("write", point, call, "writes, though said to write nothing")
        elif ask.writes is False and " FOR UPDATE" in statement.upper():
            _found("lock", point, call, 'locks rows; say writes="locks"')

    connection = db.connection()
    before = _state(db)
    event.listen(connection, "before_cursor_execute", watch)
    try:
        with db.no_autoflush:
            yield
        if _state(db) != before:
            _found("write", point, call, "changes rows, though said to write nothing")
    finally:
        event.remove(connection, "before_cursor_execute", watch)


def _transaction(db: Any) -> Any:
    return db.get_nested_transaction() or db.get_transaction()


def _mark(db: Any, point: str, call: str) -> None:
    """The nearest own save may not commit what an unexpected fault left."""
    transaction = _transaction(db)
    if transaction is not None:
        _listen()
        db.info.setdefault(_MARKS, []).append((transaction, point, call))


def _within(transaction: Any, outer: Any) -> bool:
    while transaction is not None:
        if transaction is outer:
            return True
        transaction = transaction.parent
    return False


def _refuse_swallowed(db: Any) -> None:
    current = _transaction(db)
    for transaction, point, call in db.info.get(_MARKS, ()):
        if _within(transaction, current):
            _found("swallowed", point, call, "failed, was caught, and is committed")


def _drop_undone(db: Any, undone: Any) -> None:
    if marks := db.info.get(_MARKS):
        db.info[_MARKS] = [m for m in marks if not _within(m[0], undone)]


def _drop_ended(db: Any, ended: Any) -> None:
    if ended.parent is None:
        db.info.pop(_MARKS, None)


def _listen() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    for name, heard in (
        ("before_commit", _refuse_swallowed),
        ("after_soft_rollback", _drop_undone),
        ("after_transaction_end", _drop_ended),
    ):
        if not event.contains(Session, name, heard):
            event.listen(Session, name, heard)


def _trace(
    point: str,
    key: str,
    call: str,
    ask: Ask,
    db: Any,
    tenant_id: Any,
    record: tuple[str, str] | None,
) -> None:
    """What a person sees of an entry that was left out."""
    owner = key.replace("_", " ").replace(".", ": ")
    if ask.when == "page":
        _said.set((*_said.get(), f"Part of this could not be read ({owner})."))
        return
    from dotmac_kernel.audit import write_audit_event

    # in the history of the record it was about; the point's own line otherwise
    entity_type, entity_id = record or ("extension_point", point)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        action=LEFT_OUT_ACTION,
        entity_type=entity_type,
        entity_id=entity_id,
        is_success=False,
        details={"point": point, "entry": key, "call": call},
    )


def _record(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str] | None:
    """The record a call is about, as the history names it: one that was passed,
    else the one the running action is on."""
    from dotmac_kernel import commands, doctype
    from dotmac_kernel.audit_record import record_type

    for value in (*args, *kwargs.values()):
        table = getattr(type(value), "__table__", None)
        if table is None or doctype.kind_of(table) is None:
            continue
        if found := getattr(value, "id", None):
            return record_type(table), str(found)
    press = commands._press.get()
    if press is None or press.step[2] is None:
        return None
    declared = doctype._KINDS.get(press.step[0])
    if declared is None:
        return None
    return record_type(declared[1].__table__), str(press.step[2])


def _wrapped(
    point: ExtensionPoint, key: str, call: str, ask: Ask, guard: bool, fn: Callable
) -> Callable:
    name = point.name

    def asked(*args: Any, **kwargs: Any) -> Any:
        db, tenant_id = _session(args, kwargs)
        _check_when(name, call, ask, db)
        if ask.fails == "leave_out":
            return _left_out_call(args, kwargs, db, tenant_id)
        try:
            with _watching(name, call, ask, db):
                return fn(*args, **kwargs)
        except (DomainError, ContributionError, *_refusals(ask)):
            raise
        except Exception as exc:
            _LOG.warning(
                "point %s, %s of %s failed: %s", name, call, key, exc.__class__
            )
            if guard:
                return COULD_NOT_CHECK
            if db is not None:
                _mark(db, name, call)
            raise

    def _left_out_call(
        args: tuple[Any, ...], kwargs: dict[str, Any], db: Any, tenant_id: Any
    ) -> Any:
        # without both, a save could keep no line: the fault then stops it
        if ask.when == "save" and (db is None or tenant_id is None):
            return fn(*args, **kwargs)
        nested = db.begin_nested() if db is not None else None
        try:
            with _watching(name, call, ask, db):
                found = fn(*args, **kwargs)
        except (DomainError, ContributionError, *_refusals(ask)):
            if nested is not None:
                nested.rollback()
            raise
        except Exception as exc:
            if nested is not None:
                nested.rollback()
            _LOG.warning(
                "point %s, %s of %s left out: %s", name, call, key, exc.__class__
            )
            _trace(name, key, call, ask, db, tenant_id, _record(args, kwargs))
            return ask.instead
        if nested is not None:
            nested.commit()
        return found

    return asked


def _refusals(ask: Ask) -> tuple[type[BaseException], ...]:
    """The kinds of a "no" that pass on as they are."""
    from dotmac_kernel.lists import ActionRefused, RecordChanged

    return (ActionRefused, RecordChanged, *ask.refusals)


class _Target:
    """A partner's target with its named calls wrapped; anything it doesn't
    have stays absent."""

    def __init__(
        self, point: ExtensionPoint, key: str, target: Any, guard: bool
    ) -> None:
        self._point, self._key, self._target, self._guard = point, key, target, guard
        self._asks = {ask.attr: ask for ask in point.asks or ()}

    @property
    def __class__(self) -> type:
        """Its askers filter by ``isinstance``: it stays what it was."""
        return type(self._target)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        # a class it names (a `WorkSource`'s model) is a value, not a call
        if name.startswith("_") or not callable(value) or isinstance(value, type):
            return value
        ask = self._asks.get(name)
        if ask is None:
            _found("unnamed", self._point.name, name, "no Ask names this call")
            return value
        return _wrapped(self._point, self._key, name, ask, self._guard, value)


def _partner(point: ExtensionPoint, key: str, target: Any) -> Any:
    """A target that is itself the call, or a pair holding it, is named
    ``Ask("target", ...)``. A shape the words can't be kept around is refused at
    the start."""
    named = next((ask for ask in point.asks or () if ask.attr == "target"), None)

    def kept(fn: Callable) -> Callable:
        assert named is not None
        return _wrapped(point, key, "target", named, False, fn)

    plain = inspect.isroutine(target) or isinstance(target, partial)
    own = vars(target) if plain and hasattr(target, "__dict__") else {}
    names = own if plain else dir(target)
    if named is not None and callable(target) and not isinstance(target, type):
        if kept_back := sorted(n for n in names if not n.startswith("_")):
            raise ContributionError(
                f"{point.name}: the target of {key} is called and also holds "
                f"{', '.join(kept_back)}, which the wrapped call would lose: give "
                "it a named call"
            )

    if plain:
        if named is not None:
            return kept(target)
        _found("unnamed", point.name, "target", "no Ask names this call")
        return target
    if isinstance(target, tuple) and named is not None:
        return tuple(kept(item) if callable(item) else item for item in target)
    if callable(target) and not isinstance(target, type) and named is not None:
        return kept(target)
    if isinstance(target, tuple | list | dict | set | frozenset) or callable(target):
        raise ContributionError(
            f"{point.name}: the target of {key} is a {type(target).__name__}, which "
            "these words can't be kept around: give it a named call, or say "
            "asks=() where it is only data"
        )
    return _Target(point, key, target, False)


def wrapped(point: ExtensionPoint, entry: Any) -> Any:
    """The entry as its owner gets it."""
    if not point.asks:
        return entry
    key = str(getattr(entry, point.key, ""))
    if isinstance(entry, Partner):
        return dataclasses.replace(entry, target=_partner(point, key, entry.target))
    fields = (
        {f.name for f in dataclasses.fields(entry)}
        if dataclasses.is_dataclass(entry)
        else set()
    )
    if not all(ask.attr in fields for ask in point.asks):
        return _Target(point, key, entry, False)
    changed = {}
    for ask in point.asks:
        fn = getattr(entry, ask.attr)
        if fn is None:
            continue
        guard = isinstance(entry, Check) and ask.attr == "ask"
        changed[ask.attr] = _wrapped(point, key, ask.attr, ask, guard, fn)
    return dataclasses.replace(entry, **changed)


__all__ = [
    "COULD_NOT_CHECK",
    "LEFT_OUT_ACTION",
    "REFUSING",
    "left_out_said",
    "listed",
    "said_during",
    "say",
    "say_missing",
    "wrapped",
]
