"""A read with a row lock gives the row as it is now.

SQLAlchemy keeps the values of an object the session has already loaded, so
`select(Row).with_for_update()` waits for the lock, reads the new row and hands
back the old values. `install_fresh_locked_reads()` once in every process that
opens a database: one listener on `Session` that makes a locked read of whole
objects overwrite them (`populate_existing`).

Overwriting would throw away a change that is not saved yet. So when the session
will not flush by itself and holds a modified object of a class the read loads,
nothing is overwritten: the read behaves as it did, and the class and the place
in the code are logged. `refuse_unsaved_locked_reads()`, for tests, raises
instead. Save first (`flush`), then lock. There is no opt-out; code that needs
the old value copies it before the lock.

Not covered, and unchanged: a lock that selects columns, not objects
(`select(Row.id)`), Core and text statements, `from_statement`, a lock inside a
subquery or CTE, and a value the code took before it locked.

A `noload` relation that was loaded keeps what it held; those objects are not
read again. A loaded `raise` relation raises after the read, and in an async
session a loaded lazy relation raises `MissingGreenlet` on its next use: load it
with the locked read (`selectinload`). Columns left out by `load_only` or
`defer` keep their held values. An unsaved change on any object of a class the
read loads, another row too, leaves the whole read as it was and only logs.

Nor the unlocked reads that follow a lock: rows read after a parent's lock keep
the values the session held. Such a command reads them with
`populate_existing` (after saving its own changes) or locks them too.
Money and stock code outside a shared command that holds objects from before its
lock must save its own changes and then expire them after the lock (`flush`,
then `expire_all`), so that what it reads next is the rows as they are now.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Mapper, ORMExecuteState, Session
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.strategy_options import _AbstractLoad

_log = logging.getLogger(__name__)

#: `relationship(lazy=...)` values that load with their owner.
_LOADS_WITH_OWNER = (False, "joined", "selectin", "subquery", "immediate")
_refuse = False


class UnsavedLockedReadError(RuntimeError):
    """A locked read would overwrite, or miss, a change not saved yet."""


def _entities(statement: Any) -> list[Mapper[Any]]:
    """The mappers of the whole objects the statement selects."""
    found = []
    for column in getattr(statement, "column_descriptions", ()):
        what = inspect(column.get("expr"), raiseerr=False)
        if getattr(what, "is_mapper", False) or getattr(
            what, "is_aliased_class", False
        ):
            found.append(what.mapper)
    return found


def _with_owner(mappers: list[Mapper[Any]], everything: bool) -> set[Mapper[Any]]:
    """`mappers` and all that their relationships load along, as base mappers."""
    seen: set[Mapper[Any]] = set()
    todo = list(mappers)
    while todo:
        mapper = todo.pop()
        if mapper.base_mapper in seen:
            continue
        seen.add(mapper.base_mapper)
        for one in mapper.base_mapper.self_and_descendants:
            todo += [
                link.mapper
                for link in one.relationships
                if everything or link.lazy in _LOADS_WITH_OWNER
            ]
    return seen


def _eager(strategy: Any) -> bool:
    """Whether a loader option's strategy loads with the owner."""
    return dict(strategy or ()).get("lazy") in _LOADS_WITH_OWNER[1:]


def _loaded(statement: Any) -> set[Mapper[Any]]:
    """The classes whose objects the statement would overwrite."""
    mappers = _entities(statement)
    if not mappers:
        return set()
    everything = False
    # Loader options only. `with_loader_criteria` (a tenant or organisation
    # filter) narrows rows and loads nothing.
    for option in getattr(statement, "_with_options", ()):
        if not isinstance(option, _AbstractLoad):
            continue
        elements = getattr(option, "context", None)
        if elements is None:  # a wildcard of its own: selectinload("*")
            everything = everything or _eager(option.strategy)
            continue
        for element in elements:
            if not _eager(element.strategy):
                continue
            last = element.path.path[-1]
            if isinstance(last, str):  # a wildcard under a path
                everything = True
                continue
            for part in element.path.path:
                target = getattr(part, "entity", None)
                if target is not None and hasattr(target, "relationships"):
                    mappers.append(target)
    return _with_owner(mappers, everything)


def _asked_for(statement: Any) -> tuple[bool, set[Any]]:
    """What the statement's own options load: everything, or these relations."""
    named: set[Any] = set()
    for option in getattr(statement, "_with_options", ()):
        if not isinstance(option, _AbstractLoad):
            continue
        elements = getattr(option, "context", None)
        if elements is None:
            if _eager(option.strategy):
                return True, named
            continue
        for element in elements:
            if not _eager(element.strategy):
                continue
            if isinstance(element.path.path[-1], str):
                return True, named
            named.update(element.path.path[1::2])
    return False, named


def _not_loading(state: ORMExecuteState, loaded: set[Mapper[Any]]) -> list[Any]:
    """The loaded `noload` relations of held objects: reading their owner again
    would leave them empty, so their content is put back afterwards."""
    mappers = [one for base in loaded for one in base.self_and_descendants]
    if not any(r.lazy == "noload" for one in mappers for r in one.relationships):
        return []
    everything, named = _asked_for(state.statement)
    if everything:
        return []
    kept = []
    for item in state.session.identity_map.values():
        here = inspect(item)
        if here.mapper.base_mapper not in loaded:
            continue
        for link in here.mapper.relationships:
            if link.lazy != "noload" or link in named or link.key not in here.dict:
                continue
            value = held = here.dict[link.key]
            if isinstance(value, Mapping):
                value = list(value.values())
            elif link.uselist:
                value = list(value)
            kept.append((item, link.key, held, value))
    return kept


def _place() -> str:
    """The first caller outside SQLAlchemy and this module: a place, no values."""
    frame: Any = sys._getframe(1)
    while frame is not None:
        module = str(frame.f_globals.get("__name__", ""))
        if module != __name__ and module.split(".")[0] != "sqlalchemy":
            return f"{module}:{frame.f_lineno} in {frame.f_code.co_name}"
        frame = frame.f_back
    return "unknown"


def _flushes_first(state: ORMExecuteState) -> bool:
    session = state.session
    return bool(
        session.autoflush
        and not session._flushing  # type: ignore[attr-defined]
        and state.execution_options.get("autoflush", True)
        and getattr(state.load_options, "_autoflush", True)
    )


def _fresh(state: ORMExecuteState) -> Any:
    if not state.is_select or state.is_column_load:  # `refresh` is fresh already
        return None
    if getattr(state.statement, "_for_update_arg", None) is None:
        return None
    loaded = _loaded(state.statement)
    if not loaded:
        return None
    if not _flushes_first(state):
        session = state.session
        unsaved = sorted(
            {
                type(item).__name__
                for item in session.dirty
                if inspect(item).mapper.base_mapper in loaded
                and session.is_modified(item)
            }
        )
        if unsaved:
            said = (
                f"locked read with unsaved changes to {', '.join(unsaved)} at "
                f"{_place()}: flush before the lock"
            )
            if _refuse:
                raise UnsavedLockedReadError(said)
            _log.warning(said)
            return None
    if state.execution_options.get("populate_existing"):
        return None  # the caller asked to overwrite
    kept = _not_loading(state, loaded)
    state.update_execution_options(populate_existing=True)
    if not kept:
        return None
    # Read every row here, so that the content can be put back afterwards.
    rows = state.invoke_statement().freeze()
    for item, key, held, value in kept:
        if item.__dict__.get(key) is not held:  # the read reached this one
            set_committed_value(item, key, value)
    return rows()


def install_fresh_locked_reads() -> None:
    """Make every locked ORM read of this process fresh. Safe to repeat."""
    if not event.contains(Session, "do_orm_execute", _fresh):
        event.listen(Session, "do_orm_execute", _fresh)


def refuse_unsaved_locked_reads() -> None:
    """For a test process: raise where a locked read meets unsaved changes."""
    global _refuse
    _refuse = True
    install_fresh_locked_reads()


__all__ = [
    "UnsavedLockedReadError",
    "install_fresh_locked_reads",
    "refuse_unsaved_locked_reads",
]
