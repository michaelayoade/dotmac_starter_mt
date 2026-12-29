"""Refuses a save that goes round the command road.

While a command runs, a write to any money module's table the command did not
declare is refused; so is a change to a money row the command did not lock,
whether saved by the session or written as a statement. Outside a command, a
write to a table whose status is ``road`` is refused. The hooks are installed
only where a module declares money tables.

New rows are inserts and need no lock. An insert that updates on conflict is a
change, so a command may not send one. A table that says what state its records
start in (`starting_states`) refuses a new row in any other, unless the running
command declares that it opens that table (``Command.opens``).

Only `dotmac_kernel.commands` starts a command: the names that do are private,
so no other code can call itself a command and skip the right.

What a database function writes is not seen in this process. A module closes its
functions (`function_statements`) and names the ones the app login may run
(`app_function`); `stray_functions` lists the others.

It stops mistakes, not an attacker.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import BindParameter

from dotmac_kernel.audit_record import _writes
from dotmac_kernel.modules import ModuleManifest

_Table = tuple[str, str]
#: (schema, table) of every money table, to its status.
_money: dict[_Table, str] = {}
_running: ContextVar[_Run | None] = ContextVar("dotmac_command", default=None)
#: Anything that could write; without it a statement is only read.
_UPSERT = re.compile(
    r"\bon\s+(conflict\b.*?\bdo\s+update\b|duplicate\s+key\s+update\b)",
    re.I | re.S,
)
#: (schema, table) to the column and the states a new record may have.
_starts: dict[_Table, tuple[str, frozenset[str]]] = {}
#: Every open money table: its module and its named writers.
_writers: dict[_Table, tuple[str, frozenset[str]]] = {}
#: (schema, function) the app login may run, named by the module.
_app_functions: set[_Table] = set()
#: The session whose save has been checked and is being written.
_flushing: ContextVar[Session | None] = ContextVar("dotmac_flushing", default=None)
_MAY_WRITE = re.compile(r"\b(insert|update|delete|merge|truncate|copy)\b", re.I)


class UnguardedWriteError(RuntimeError):
    """A money table was about to be written past the command road."""


class RuleWriteRefused(UnguardedWriteError):
    """A rule was about to write what only a person may."""


#: Rights and ways of signing in: the kernel's own, in no module's manifest.
_RIGHTS_TABLES = (
    "roles",
    "role_rights",
    "party_role_grants",
    "party_role_grant_history",
    "second_step_role_rules",
    "session_role_limits",
    "access_holds",
    "user_credentials",
    "second_factors",
    "portal_accesses",
    "portal_second_factors",
    "second_factor_recovery_codes",
    "auth_sessions",
    "machine_credentials",
    # a setting can switch off a limit or a check
    "domain_settings",
)
#: Access given by modules, in their own schemas.
_GRANT_TABLES = frozenset(
    {"document_access_grants", "support_access_grants", "remote_access_grants"}
)
#: Modules whose every table is a decision, money (prices, discounts, holds,
#: waiting charges and arrangements among it) or staff money.
_CLOSED_MODULES = frozenset(
    {
        "approvals",
        "banking",
        "payroll",
        "payments",
        "money_flows",
        "collections",
        "sales",
        "subscriptions",
        "service_catalog",
    }
)
_BANK_DETAILS = re.compile(r"(^|_)(bank_account|payee|payment_choice)")
#: (schema, table) no rule may write.
_closed: set[_Table] = {("public", name) for name in _RIGHTS_TABLES}
#: What the running rule tried; None outside a rule.
_by_rule: ContextVar[list[str] | None] = ContextVar("dotmac_by_rule", default=None)


def rule_closed(module: ModuleManifest) -> set[str]:
    """The tables of ``module`` no rule may write: money and stock, approvals,
    bank details and staff money. One answer for actions and for effects."""
    held = {t.table for t in module.money_tables if t.kind in ("money", "quantity")}
    if module.code in _CLOSED_MODULES:
        return held | set(module.tables)
    return held | {
        t for t in module.tables if t in _GRANT_TABLES or _BANK_DETAILS.search(t)
    }


def close_to_rules(modules: Iterable[ModuleManifest]) -> None:
    for module in modules:
        schema = module.db_schema or "public"
        _closed.update((schema, table) for table in rule_closed(module))


@contextmanager
def by_rule() -> Iterator[list[str]]:
    """While a rule's effect runs, a write to a closed table is refused. Yields
    what was tried, so that an effect which swallows the refusal is still known."""
    if not event.contains(Engine, "before_cursor_execute", _check):
        _listen()
    tried: list[str] = []
    token = _by_rule.set(tried)
    try:
        yield tried
    finally:
        _by_rule.reset(token)


def under_a_rule() -> bool:
    """Whether a rule is doing this, for a command that refuses a rule what a
    person may still do."""
    return _by_rule.get() is not None


def refused_words(table: str) -> str:
    return (
        f"A rule may not write {table}: money, approvals, rights and bank details"
        " are a person's."
    )


def _refuse_the_rule(statement: str, context: Any) -> None:
    tried = _by_rule.get()
    if tried is None:
        return
    for _, schema, name in _written(statement, context):
        for closed_schema, closed_name in _closed:
            if name.lower() == closed_name and schema.lower() in ("", closed_schema):
                tried.append(closed_name)
                raise RuleWriteRefused(refused_words(closed_name))


def _listen() -> None:
    event.listen(Engine, "before_cursor_execute", _check)
    event.listen(Session, "before_flush", _before_flush)
    event.listen(Session, "after_flush", _after_flush)


@dataclass
class _Run:
    """The command that is running."""

    tables: frozenset[_Table]
    module: str = ""
    #: The rows it locked, by identity; holding them keeps the identities.
    held: dict[int, object] = field(default_factory=dict)
    #: The rows it made itself in its own tables: its to change, as locked ones.
    made: dict[int, object] = field(default_factory=dict)
    #: Tables in which this command may make a record in any state.
    opens: frozenset[_Table] = frozenset()
    #: The command named its root and locked it (`hold_under_root`).
    rooted: bool = False
    #: Road tables opened by a named door: a changed row is locked there too.
    doors: frozenset[_Table] = frozenset()
    #: Another module writing its own inside the command (`told`); it locks
    #: its rows itself.
    told: bool = False


def guard(modules: Iterable[ModuleManifest]) -> None:
    """Watch the money tables of ``modules``; nothing where none has any."""
    for module in modules:
        schema = module.db_schema or ""
        for table in module.money_tables:
            _money[(schema, table.table)] = table.status
            # an open table's other writers; a road table's named doors
            if table.status == "open" or table.writers:
                _writers[(schema, table.table)] = (
                    module.code,
                    frozenset(table.writers),
                )
    if _money and not event.contains(Engine, "before_cursor_execute", _check):
        _listen()


def starting_states(model: type, column: str, *states: str) -> None:
    """A new ``model`` record has ``column`` in one of ``states``."""
    if not states:
        raise ValueError("name at least one starting state")
    table: Any = model.__table__  # type: ignore[attr-defined]
    if column not in table.c:
        raise ValueError(f"{table.name!r} has no column {column!r}")
    _starts[(table.schema or "public", table.name)] = (column, frozenset(states))


def app_function(schema: str, name: str) -> None:
    """The app login runs ``schema.name``; its module answers for what it writes."""
    _app_functions.add((schema, name))


def function_statements(signature: str, *, app: bool) -> tuple[str, ...]:
    """For the module migration that adds a function, given as
    ``schema.name(types)``: nobody runs it unless it is meant for the app."""
    if not _SIGNATURE.fullmatch(signature):
        raise ValueError(f"not a function signature: {signature!r}")
    closed = f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC"
    if not app:
        return (closed,)
    return (closed, f"GRANT EXECUTE ON FUNCTION {signature} TO app_user")


def stray_functions(connection: Any, modules: Iterable[ModuleManifest]) -> list[str]:
    """Functions in a money module's schema that the app login may run and no
    module named. A trigger function cannot be called and is left out."""
    schemas = sorted({m.db_schema for m in modules if m.money_tables and m.db_schema})
    if not schemas:
        return []
    found = connection.execute(
        text(
            "SELECT n.nspname, p.proname FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = ANY(:schemas) "
            "AND p.prorettype <> 'trigger'::regtype "
            "AND has_function_privilege('app_user', p.oid, 'EXECUTE')"
        ),
        {"schemas": schemas},
    )
    return sorted(
        f"{schema}.{name}"
        for schema, name in found
        if (schema, name) not in _app_functions
    )


#: The setting the road's database trigger reads (kernel 0052).
_ROAD = "dotmac.road"
_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")
_SIGNATURE = re.compile(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\([a-z0-9_ ,.\[\]]*\)")


def road_table_statements(schema: str, table: str) -> tuple[str, ...]:
    """For the module migration that closes a table: only its commands and the
    migrations write it from then on. Needs kernel migration 0052."""
    for name in (schema, table):
        if not _IDENTIFIER.fullmatch(name):
            raise ValueError(f"not a plain name: {name!r}")
    where = f"{schema}.{table}"
    refuse = "EXECUTE FUNCTION public.dotmac_road_only()"
    return (
        f"CREATE TRIGGER road_only BEFORE INSERT OR UPDATE OR DELETE ON {where} "
        f"FOR EACH ROW {refuse}",
        f"CREATE TRIGGER road_only_truncate BEFORE TRUNCATE ON {where} "
        f"FOR EACH STATEMENT {refuse}",
        f"REVOKE DELETE, TRUNCATE ON {where} FROM app_user",
    )


@contextmanager
def _road_open(
    db: Session, module: ModuleManifest, writes: Iterable[type]
) -> Iterator[None]:
    """Tell the database which road tables this command writes, for the block.

    Put back afterwards; after an error the savepoint's rollback puts it back.
    """
    road = {item.table for item in module.money_tables if item.status == "road"}
    opened = [
        f"{module.db_schema}.{table}"
        for model in writes
        if (table := model.__tablename__) in road  # type: ignore[attr-defined]
    ]
    with _trigger_open(db, opened):
        yield


@contextmanager
def _trigger_open(db: Session, opened: list[str]) -> Iterator[None]:
    """The road trigger lets ``opened`` (``schema.table``) be written for the
    block."""
    if not opened or db.get_bind().dialect.name != "postgresql":
        yield
        return
    put = text("SELECT set_config(:name, :value, true)")
    before = db.scalar(text("SELECT current_setting(:name, true)"), {"name": _ROAD})
    db.execute(put, {"name": _ROAD, "value": f",{','.join(opened)},"})
    yield
    db.flush()
    db.execute(put, {"name": _ROAD, "value": before or ""})


def command_module() -> str | None:
    """The module whose command is running, or None. What "through the document"
    means: known from the road, never taken as a parameter."""
    run = _running.get()
    return None if run is None else run.module


def command_declares(schema: str | None, table: str) -> bool:
    """Whether the running command declares that it writes the table."""
    run = _running.get()
    return run is not None and (schema or "", table) in run.tables


@contextmanager
def _outside() -> Iterator[None]:
    """The road hands over to the ledger, whose tables its own rules guard."""
    token = _running.set(None)
    try:
        yield
    finally:
        _running.reset(token)


@contextmanager
def _running_command(
    module: ModuleManifest,
    writes: Iterable[type],
    opens: Iterable[type] = (),
    *,
    rooted: bool = False,
) -> Iterator[None]:
    """The command of ``module`` that declares ``writes`` is running."""
    schema = module.db_schema or ""
    tables = frozenset(
        (schema, model.__tablename__)  # type: ignore[attr-defined]
        for model in writes
    )
    opened = frozenset(
        (schema, model.__tablename__)  # type: ignore[attr-defined]
        for model in opens
    )
    token = _running.set(_Run(tables, module.code, opens=opened, rooted=rooted))
    try:
        yield
    finally:
        _running.reset(token)


def hold_under_root(db: Session, rows: Iterable[Any]) -> None:
    """Lock rows of the running command late. Only its own declared tables, and
    only under its locked root: every writer of them locks that root first. A
    road table opened by a door is locked here too."""
    run = _running.get()
    if run is None:
        return
    for row in list(rows):
        table = row.__table__
        key = (table.schema or "", table.name)
        if not (run.rooted or key in run.doors) or key not in run.tables:
            raise UnguardedWriteError(f"{table.name}: not under this command's root")
        db.refresh(row, with_for_update=True)
        run.held[id(row)] = row


@contextmanager
def told(db: Session, module: str, writer: str) -> Iterator[None]:
    """Another module is told inside the running command and writes its own, in
    that save: only the money tables of ``module`` that name ``writer``. An open
    table locks its rows itself.

    A road table names a door as ``"module:writer"``: it opens only while that
    module's command runs, for the database trigger too, and a changed row is
    locked there (`hold_under_root`). The one exception to "its commands only".
    Outside a command nothing opens."""
    run = _running.get()
    if run is None:
        yield
        return
    db.flush()  # what the command wrote is judged as the command's
    tables, doors = set(), set()
    door = f"{run.module}:{writer}"
    for table, (owner, names) in _writers.items():
        if owner != module:
            continue
        if _money.get(table) != "road":
            if writer in names:
                tables.add(table)
        elif door in names:
            tables.add(table)
            doors.add(table)
        elif any(name.endswith(f":{writer}") for name in names):
            raise UnguardedWriteError(
                f"{table[1]}: {writer!r} is no door for a command of {run.module!r}"
            )
    opened = sorted(f"{schema}.{name}" for schema, name in doors)
    token = _running.set(
        _Run(frozenset(tables), module, doors=frozenset(doors), told=True)
    )
    try:
        # A savepoint closes the trigger again when an error here is caught.
        with db.begin_nested() if doors else nullcontext():
            with _trigger_open(db, opened):
                yield
                db.flush()  # what was told is judged as its owner's
    finally:
        _running.reset(token)


def _hold(rows: Iterable[object]) -> None:
    """The running command has locked ``rows``."""
    run = _running.get()
    if run is not None:
        run.held.update((id(row), row) for row in rows)


def _held_rows() -> list[object]:
    run = _running.get()
    return [] if run is None else list(run.held.values())


def _is_held(run: _Run, row: object) -> bool:
    return id(row) in run.held or id(row) in run.made


def _make_own(run: _Run, row: object) -> None:
    table = getattr(row, "__table__", None)
    if table is not None and (table.schema or "", table.name) in run.tables:
        run.made[id(row)] = row


def _by_the_session(run: _Run) -> bool:
    """Whether a statement comes from a session's checked save. A save that
    failed has stopped flushing, so nothing is left open behind it."""
    return _saving()


def _saving() -> bool:
    session = _flushing.get()
    return session is not None and bool(getattr(session, "_flushing", False))


def _born_allowed(run: _Run | None, table: _Table, state: object) -> None:
    column, states = _starts[table]
    if run is not None and table in run.opens:
        return
    if str(getattr(state, "value", state)) not in states:
        raise UnguardedWriteError(
            f"{table[1]}: a new record starts with {column} in "
            f"{', '.join(sorted(states))}"
        )


def _given(column: Any) -> object:
    """What the model or the database puts in a column nobody set."""
    if column.default is not None and column.default.is_scalar:
        return column.default.arg
    if column.server_default is not None:
        said = getattr(column.server_default, "arg", None)
        return str(getattr(said, "text", said)).split("::")[0].strip("'")
    return None


def _new_row(run: _Run | None, row: object) -> None:
    table = getattr(row, "__table__", None)
    if table is None:
        return
    key = (table.schema or "public", table.name)
    if key not in _starts:
        return
    column = table.c[_starts[key][0]]
    attribute = sa_inspect(row).mapper.get_property_by_column(column).key
    state = getattr(row, attribute)
    _born_allowed(run, key, _given(column) if state is None else state)


def _new_by_statement(run: _Run | None, key: _Table, context: Any) -> None:
    """A bulk or Core insert: every row it adds says its state plainly."""
    if run is not None and key in run.opens:
        return
    compiled = getattr(context, "compiled", None)
    statement: Any = getattr(compiled, "statement", None)
    table = getattr(statement, "table", None)
    if (
        table is None
        or not context.isinsert
        or (table.schema or "public", table.name) != key
        or statement.select is not None
    ):
        raise UnguardedWriteError(
            f"{key[1]}: the new record's state cannot be read from this statement"
        )
    name = _starts[key][0]
    for column, value in (statement._values or {}).items():
        said = getattr(column, "key", column)
        if said == name and not isinstance(value, BindParameter):
            raise UnguardedWriteError(f"{key[1]}: {name} is given as a value")
    for row in context.compiled_parameters:
        states = [
            value
            for given, value in row.items()
            if given == name or re.fullmatch(f"{name}_m\\d+", given)
        ]
        for value in states or [_given(table.c[name])]:
            _born_allowed(run, key, value)


def _money_table(row: object) -> str | None:
    table = getattr(row, "__table__", None)
    if table is None:
        return None
    schema = table.schema or ""
    for money_schema, money_name in _money:
        if table.name == money_name and schema in (money_schema, ""):
            return money_name
    return None


def _by_a_door(run: _Run, row: object) -> bool:
    table = getattr(row, "__table__", None)
    return table is not None and (table.schema or "", table.name) in run.doors


def _before_flush(session: Session, context: Any, instances: Any) -> None:
    _flushing.set(None)
    run = _running.get()
    for row in session.new:
        _new_row(run, row)
        if run is not None:
            _make_own(run, row)
    if run is not None:
        changed = [
            row
            for row in session.dirty
            if session.is_modified(row, include_collections=False)
        ]
        for row in (*changed, *session.deleted):
            name = _money_table(row)
            free = run.told and not _by_a_door(run, row)
            if name and not (free or _is_held(run, row)):
                raise UnguardedWriteError(
                    f"{name}: this command has not locked the row"
                )
    _flushing.set(session)


def _after_flush(session: Session, context: Any) -> None:
    _flushing.set(None)


def _allowed(declared: frozenset[_Table] | None, table: _Table, status: str) -> None:
    if declared is not None and table not in declared:
        raise UnguardedWriteError(f"{table[1]}: the running command did not declare it")
    if declared is None and status == "road":
        raise UnguardedWriteError(f"{table[1]} is written through its commands only")


def _written(statement: str, context: Any) -> list[tuple[str, str, str]]:
    """(verb, schema, table) for each table the statement writes."""
    compiled = getattr(context, "compiled", None)
    if (
        compiled is not None
        and (context.isinsert or context.isupdate or context.isdelete)
        and not statement.lstrip()[:4].upper() == "WITH"
    ):
        table = compiled.statement.table
        verb = "insert" if context.isinsert else "change"
        # A model's schema is known; unstated, it is not a module's schema.
        return [(verb, table.schema or "public", table.name)]
    if not _MAY_WRITE.search(statement):
        return []
    return list(_writes(statement))


def _check(
    connection: Any,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    from dotmac_kernel.module_choice import ModuleSwitchedOff, switched_off

    _refuse_the_rule(statement, context)
    run = _running.get()
    upsert = _MAY_WRITE.search(statement) and _UPSERT.search(statement)
    for verb, schema, name in _written(statement, context):
        adding = verb.lower().startswith(("insert", "copy"))
        if adding and schema and switched_off(schema.lower()):
            raise ModuleSwitchedOff(f"{schema}.{name}")
        if adding and not _saving():
            for key in _starts:
                if key[1] == name.lower() and schema.lower() in ("", key[0]):
                    _new_by_statement(run, key, context)
        for (money_schema, money_name), status in _money.items():
            if name.lower() != money_name or (
                schema and money_schema and schema.lower() != money_schema
            ):
                continue
            declared = None if run is None else run.tables
            _allowed(declared, (money_schema, money_name), status)
            added = adding and not upsert
            if run is not None and not added and not _by_the_session(run):
                raise UnguardedWriteError(
                    f"{money_name}: a statement changes rows this command "
                    "has not locked"
                )


__all__ = [
    "RuleWriteRefused",
    "UnguardedWriteError",
    "app_function",
    "by_rule",
    "close_to_rules",
    "refused_words",
    "rule_closed",
    "command_module",
    "function_statements",
    "guard",
    "hold_under_root",
    "road_table_statements",
    "starting_states",
    "stray_functions",
    "told",
    "under_a_rule",
]
