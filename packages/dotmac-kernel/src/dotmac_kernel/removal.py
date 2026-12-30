"""Take a module off, and put it back, without leaving anything behind.

Each module's migration calls :func:`install_sql`. That records the module as
on, makes one database function answering "what still depends on me" and guards
the module's tables against new work. The function and the guards stay in the
database when the module is not loaded.

:func:`take_off` holds one lock, which every server asks for at start
(:func:`server_refusal`), and asks the function with a second login that may only
run it, because an ordinary login sees one organisation and could count zero.
Anything open, or no count, leaves the module on. Without ``apply`` nothing is
changed. Nothing here deletes a row: what was filled in stays stored.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import cast

import sqlalchemy as sa
from sqlalchemy import DateTime, Text, create_engine, func, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.pool import NullPool

from dotmac_kernel.doctype import Record, described, kind_of
from dotmac_kernel.migrations.upgrade_check import other_logins
from dotmac_kernel.models import Base
from dotmac_kernel.modules import ModuleManifest

__all__ = [
    "main",
    "Found",
    "ModuleState",
    "Part",
    "RemovalRefused",
    "close",
    "composition_refusal",
    "install_sql",
    "running_part",
    "server_refusal",
    "take_off",
    "turn_on",
]

_LOG = logging.getLogger(__name__)
COUNTER = "module_counter"
_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_LOCK = "pg_catalog.hashtext('dotmac:modules')"


class RemovalRefused(RuntimeError):
    """The module stays as it was, and why."""


@described(tenant_rows=False)
class ModuleState(Base):
    """One row per installed module that can be taken off."""

    __tablename__ = "module_states"
    __table_args__ = (
        sa.CheckConstraint(
            "state IN ('on', 'closing', 'off')", name="ck_module_states_state"
        ),
    )

    module: Mapped[str] = mapped_column(Text, primary_key=True)
    schema_name: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default="on")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


@dataclass(frozen=True, slots=True)
class Part:
    """One thing that can depend on a module: ``query`` returns the ``id`` of
    every record that does, in every organisation."""

    kind: str
    reason: str
    query: str


@dataclass(frozen=True, slots=True)
class Found:
    kind: str
    reason: str
    number: int
    examples: tuple[str, ...]

    def __str__(self) -> str:
        first = ", ".join(self.examples)
        return f"{self.number} {self.kind} ({self.reason}), first: {first}"


def _named(*parts: str) -> None:
    for part in parts:
        if not _NAME.fullmatch(part):
            raise ValueError(f"not a plain name: {part!r}")


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def running_part(cls: type[Record]) -> Part:
    """The status part, taken from the class's lifecycle."""
    kind = kind_of(cls.__table__)  # type: ignore[arg-type]
    if kind is None or not kind.lifecycle.running:
        raise ValueError(f"{cls.__name__} declares no running statuses")
    table = cast(sa.Table, cls.__table__)
    where = f"{table.schema or 'public'}.{table.name}"
    states = ", ".join(map(_literal, kind.lifecycle.running))
    return Part(
        kind.code,
        "still running",
        f"SELECT id FROM {where} WHERE {kind.lifecycle.column} IN ({states})",  # noqa: S608 -- checked names
    )


def install_sql(
    module: str,
    schema: str,
    *,
    parts: Sequence[Part],
    guarded: Sequence[str],
    status: tuple[str, str, Sequence[str]] | None = None,
    counter: str = COUNTER,
) -> list[str]:
    """The statements of a module's migration.

    ``guarded`` names the module's tables that take no new row unless the module
    is on. ``status`` (table, column, running statuses) also refuses to set an
    ended record running again. Running it again never turns a module on.
    """
    _named(module, schema, counter, *guarded)
    function = f"{schema}.still_depends"
    selects = (
        [
            f"SELECT {_literal(p.kind)}::text, {_literal(p.reason)}::text, "  # noqa: S608 -- the module's own queries
            "count(*), (pg_catalog.array_agg(q.id::text ORDER BY q.id::text))[1:5] "
            f"FROM ({p.query}) AS q HAVING count(*) > 0"
            for p in parts
        ]
        or ["SELECT ''::text, ''::text, 0::bigint, ARRAY[]::text[] WHERE false"]
    )
    out = [
        "INSERT INTO public.module_states (module, schema_name) VALUES "  # noqa: S608 -- checked names
        f"({_literal(module)}, {_literal(schema)}) ON CONFLICT (module) DO NOTHING",
        f"CREATE OR REPLACE FUNCTION {function}() RETURNS TABLE "
        "(kind text, reason text, number bigint, examples text[]) "
        "LANGUAGE sql STABLE SECURITY DEFINER "
        "SET search_path = pg_catalog, pg_temp SET row_security = off "
        "AS $fn$ " + " UNION ALL ".join(selects) + " $fn$",
        f"REVOKE ALL ON FUNCTION {function}() FROM PUBLIC",
        "DO $do$ BEGIN IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = "
        f"{_literal(counter)}) THEN GRANT USAGE ON SCHEMA {schema} TO {counter}; "
        f"GRANT EXECUTE ON FUNCTION {function}() TO {counter}; END IF; END $do$",
    ]
    for table in guarded:
        words = [module]
        event = "INSERT"
        if status and status[0] == table:
            _named(status[1])
            words += [status[1], *status[2]]
            event = "INSERT OR UPDATE"
        out.append(
            f"CREATE OR REPLACE TRIGGER {table}_new_work BEFORE {event} "
            f"ON {schema}.{table} "
            "FOR EACH ROW EXECUTE FUNCTION public.dotmac_refuse_new_work("
            f"{', '.join(map(_literal, words))})"
        )
    return out


@contextmanager
def _locked(url: str) -> Iterator[Connection]:
    """A connection holding the one lock over which modules are loaded."""
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            if not conn.execute(
                text(f"SELECT pg_catalog.pg_try_advisory_lock({_LOCK})")
            ).scalar():
                raise RemovalRefused("modules are being changed by another run")
            yield conn  # the lock ends with the session
    finally:
        engine.dispose()


def _state(conn: Connection, module: str) -> tuple[str, str]:
    row = conn.execute(
        text("SELECT state, schema_name FROM public.module_states WHERE module = :m"),
        {"m": module},
    ).first()
    if row is None:
        raise RemovalRefused(f"module {module!r} declares no way to be taken off")
    return str(row[0]), str(row[1])


def _set(conn: Connection, module: str, state: str) -> None:
    conn.execute(
        text(
            "UPDATE public.module_states SET state = :s, changed_at = now() "
            "WHERE module = :m"
        ),
        {"s": state, "m": module},
    )


def close(url: str, module: str, *, apply: bool = False) -> str:
    """Take no new work; ending work stays possible. Returns the state."""
    with _locked(url) as conn:
        state, _ = _state(conn, module)
        if state == "on" and apply:
            _set(conn, module, "closing")
            return "closing"
        return state


def _operator(by: str) -> str:
    if not by.strip():
        raise RemovalRefused("say who is doing it: --by NAME")
    return by.strip()[:200]


def _history(conn: Connection, module: str, action: str, by: str) -> None:
    """The line in the platform's history. Written before the state changes: a
    change never goes without one."""
    from dotmac_kernel.audit import insert_platform_audit_event
    from dotmac_kernel.audit_actions import (
        AuditActionRegistry,
        AuditActionsNotInstalledError,
        active_audit_actions,
        install_audit_actions,
    )

    try:
        active_audit_actions()
    except AuditActionsNotInstalledError:  # the command builds no app
        install_audit_actions(AuditActionRegistry.from_manifests(()))
    insert_platform_audit_event(
        conn,
        action=action,
        entity_type="module",
        entity_id=module,
        details={"operator": by},
    )


def turn_on(url: str, module: str, *, apply: bool = False, by: str = "") -> str:
    """Take work again. Returns the state. ``by``: the operator's name."""
    who = _operator(by) if apply else ""
    with _locked(url) as conn:
        state, _ = _state(conn, module)
        if apply:
            _history(conn, module, "kernel.modules.turned_on", who)
            _set(conn, module, "on")
            return "on"
        return state


def _count(counter_url: str, schema: str) -> tuple[Found, ...]:
    _named(schema)
    engine = create_engine(counter_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            wide = conn.execute(
                text(
                    "SELECT r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR "
                    "EXISTS (SELECT FROM pg_catalog.pg_class c "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f') AND n.nspname "
                    "NOT IN ('pg_catalog', 'information_schema') AND "
                    "pg_catalog.has_table_privilege(c.oid, "
                    "'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')) "
                    "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
                )
            ).scalar_one()
            if wide:
                raise RemovalRefused("the counting login can do more than count")
            rows = conn.execute(
                text(f"SELECT * FROM {schema}.still_depends()")  # noqa: S608 -- checked name
            ).all()
    finally:
        engine.dispose()
    return tuple(Found(r[0], r[1], int(r[2]), tuple(r[3])) for r in rows)


def take_off(
    url: str, counter_url: str, module: str, *, apply: bool = False, by: str = ""
) -> tuple[Found, ...]:
    """Mark ``module`` off when nothing depends on it.

    Returns what still depends on it; empty means nothing does (and, with
    ``apply``, that it is now off). Servers and workers must be stopped. A
    refusal or a count that cannot be taken raises. With ``apply``, every other
    outcome than off leaves the module on. ``by``: the operator's name.
    """
    who = _operator(by) if apply else ""
    with _locked(url) as conn:
        state, schema = _state(conn, module)
        if state == "off":
            raise RemovalRefused(f"module {module!r} is already off")
        off = False
        try:
            if apply:
                _set(conn, module, "closing")
            counter = sa.make_url(counter_url).username or ""
            if there := sorted(set(other_logins(conn)) - {counter}):
                raise RemovalRefused(
                    f"these logins are still connected: {', '.join(there)}"
                )
            try:
                found = _count(counter_url, schema)
            except RemovalRefused:
                raise
            except Exception as error:  # the database's own text is not repeated
                raise RemovalRefused(
                    f"module {module!r} cannot be counted ({type(error).__name__})"
                ) from None
            if apply and not found:
                _history(conn, module, "kernel.modules.taken_off", who)
                _set(conn, module, "off")
                off = True
            return found
        finally:
            if apply and not off:
                _set(conn, module, "on")


def server_refusal(conn: Connection, loaded: AbstractSet[str]) -> str:
    """Why a server loading ``loaded`` may not start; empty when it may.

    Asked inside one transaction, which holds the lock shared until it ends.
    """
    if not conn.execute(
        text(f"SELECT pg_catalog.pg_try_advisory_xact_lock_shared({_LOCK})")
    ).scalar():
        return "modules are being changed; start again when that is done"
    missing = sorted(
        str(module)
        for module in conn.execute(
            text("SELECT module FROM public.module_states WHERE state <> 'off'")
        ).scalars()
        if module not in loaded
    )
    stopped = sorted(
        str(module)
        for module in conn.execute(
            text("SELECT module FROM public.module_states WHERE state <> 'on'")
        ).scalars()
        if module in loaded
    )
    if stopped:
        _LOG.warning(
            "these listed modules take no new work: %s. Turn one on: python -m "
            "dotmac_kernel.removal MODULE --back --apply --by NAME",
            ", ".join(stopped),
        )
    if missing:
        return (
            "this database has modules the application's list no longer holds: "
            f"{', '.join(missing)}. Put them back, or take each off with the version "
            "that has it: python -m dotmac_kernel.removal MODULE (what is open is "
            "listed; --apply --by NAME takes it off)."
        )
    return ""


def composition_refusal(conn: Connection, manifests: Sequence[ModuleManifest]) -> str:
    """Why a composition and this database don't belong together, for a server
    command, which no start check stands in front of; empty when they do. Both
    ways: a module the database has and the composition doesn't
    (:func:`server_refusal`), and one whose tables were never made here."""
    if said := server_refusal(conn, {manifest.code for manifest in manifests}):
        return said
    absent = [
        manifest.code
        for manifest in manifests
        if manifest.db_schema
        and conn.execute(
            text("SELECT pg_catalog.to_regnamespace(:name) IS NULL"),
            {"name": manifest.db_schema},
        ).scalar()
    ]
    if absent:
        return (
            "this database was never upgraded with these modules of the "
            f"composition: {', '.join(sorted(absent))}"
        )
    return ""


def main(argv: Sequence[str] | None = None) -> int:
    """``take_off`` as a command: what is open, and with ``--apply --by NAME``
    the module marked off; ``--back`` turns a module on again. Reads
    ``MIGRATION_DATABASE_URL``, and ``MODULE_COUNTER_URL`` to take off."""
    args = list(sys.argv[1:] if argv is None else argv)
    by = ""
    if "--by" in args:
        at = args.index("--by")
        by = " ".join(args[at + 1 : at + 2])
        del args[at : at + 2]
    apply = "--apply" in args
    back = "--back" in args
    names = [item for item in args if item not in ("--apply", "--back")]
    url = os.getenv("MIGRATION_DATABASE_URL", "")
    counter = os.getenv("MODULE_COUNTER_URL", "")
    if len(names) != 1 or not url or not (counter or back):
        print(
            "usage: python -m dotmac_kernel.removal MODULE [--back] "
            "[--apply --by NAME], with MIGRATION_DATABASE_URL and, to take off, "
            "MODULE_COUNTER_URL",
            file=sys.stderr,
        )
        return 2
    try:
        if back:
            print(f"{names[0]}: {turn_on(url, names[0], apply=apply, by=by)}")
            return 0
        found = take_off(url, counter, names[0], apply=apply, by=by)
    except RemovalRefused as refused:
        print(str(refused), file=sys.stderr)
        return 1
    for item in found:
        print(item)
    if found:
        return 1
    print(f"{names[0]}: nothing is open" + ("; taken off" if apply else ""))
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
