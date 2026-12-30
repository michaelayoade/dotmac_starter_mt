"""What the database keeps of every listed module, written at each upgrade.

The application that loses a module can't ask it anything, and its login sees one
organisation. So after the migrations, with their login, each listed module gets
its `removal.install_sql` from its declarations: kinds that are still running,
its ``still_open`` rows, the events only it hears and its waiting tasks. No
module writes a migration for this.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.engine import Connection

from dotmac_kernel.doctype import kinds_by_table
from dotmac_kernel.removal import Part, install_sql

_LOG = logging.getLogger(__name__)
_JOBS: Final = "durable_timers"
_WAITING: Final = "status IN ('queued', 'waiting', 'running')"


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _has_schema(connection: Connection, schema: str) -> bool:
    return (
        connection.execute(
            text("SELECT pg_catalog.to_regnamespace(:s)"), {"s": schema}
        ).scalar()
        is not None
    )


def _exists(connection: Connection, table: str) -> bool:
    return (
        connection.execute(
            text("SELECT pg_catalog.to_regclass(:t)"), {"t": table}
        ).scalar()
        is not None
    )


def _kind_parts(manifest: Any) -> list[tuple[str, Part]]:
    """``(table, part)`` of each kind of the module with running statuses."""
    found = []
    platform = set(getattr(manifest, "platform_tables", ()))
    for kind, model in kinds_by_table().values():
        table: Any = model.__table__
        mine = (
            table.schema == manifest.db_schema
            if table.schema
            else table.name in platform
        )
        running = set(kind.lifecycle.running)
        if not mine or not running:
            continue
        ends = sorted(
            {
                action.right
                for action in kind.lifecycle.actions
                if running & set(action.from_states)
                and action.to
                and action.to not in running
            }
        )
        reason = "still running" + (f"; ended by {', '.join(ends)}" if ends else "")
        where = f"{table.schema or 'public'}.{table.name}"
        states = ", ".join(map(_literal, sorted(running)))
        query = (
            f"SELECT {_counted(where)} FROM {where} "  # noqa: S608
            f"WHERE {kind.lifecycle.column} IN ({states})"
        )
        found.append((where, Part(kind.code, reason, query)))
    return found


def _declared_parts(manifest: Any) -> list[tuple[str, Part]]:
    found = []
    for item in manifest.still_open or ():
        where = f"{manifest.db_schema}.{item.table}"
        name = f"{item.named_by} AS id" if item.named_by else _counted(where)
        query = f"SELECT {name} FROM {where} WHERE {item.where}"  # noqa: S608
        found.append((where, Part(item.table, item.reason, query)))
    return found


def _unsaid(manifest: Any) -> list[Part]:
    """A module that keeps money and has not said when it is settled: nobody can
    tell it is empty, so it never counts as empty."""
    keeps = manifest.keeps_money or any(
        table.status != "reference" for table in manifest.money_tables
    )
    if not keeps or manifest.still_open is not None:
        return []
    said = "this module has not said when its money is settled"
    return [Part("money", said, "SELECT 'the whole module'::text AS id")]


def _heard_only_here(
    manifest: Any, manifests: Sequence[Any], own: frozenset[str]
) -> list[str]:
    others = {
        handler.event_type
        for other in manifests
        if other.code != manifest.code
        for handler in other.event_handlers
    }
    mine = {handler.event_type for handler in manifest.event_handlers}
    return sorted(mine - others - own)


def _waiting_parts(
    manifest: Any, manifests: Sequence[Any], own: frozenset[str]
) -> list[tuple[str, Part]]:
    """Events only this module hears, and its tasks not yet done."""
    found = []
    if types := _heard_only_here(manifest, manifests, own):
        names = ", ".join(map(_literal, types))
        for table in ("public.outbox_events", "public.platform_outbox_events"):
            query = (
                f"SELECT id FROM {table} "  # noqa: S608 -- declared names
                f"WHERE status IN ('pending', 'claimed') AND event_type IN ({names})"
            )
            part = Part("events", "waiting, and only this module hears them", query)
            found.append((table, part))
    jobs = next((m for m in manifests if m.code == _JOBS), None)
    if jobs is not None and manifest.tasks:
        for name in ("task_runs", "platform_task_runs"):
            where = f"{jobs.db_schema}.{name}"
            query = (
                f"SELECT id FROM {where} "  # noqa: S608 -- declared names
                f"WHERE module_code = {_literal(manifest.code)} AND {_WAITING}"
            )
            part = Part("tasks", "queued and not done", query)
            found.append((where, part))
    return found


def clear(connection: Connection) -> None:
    """Drop the counting functions and guards before migrations run: they stand
    on tables and schemas a downgrade takes away. `write` puts them back."""
    triggers = connection.execute(
        text(
            "SELECT n.nspname, c.relname, t.tgname FROM pg_catalog.pg_trigger t "
            "JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE t.tgfoid = pg_catalog.to_regprocedure("
            "'public.dotmac_refuse_new_work()')"
        )
    ).all()
    for schema, table, name in triggers:
        connection.exec_driver_sql(f'DROP TRIGGER "{name}" ON "{schema}"."{table}"')
    functions = connection.execute(
        text(
            "SELECT n.nspname FROM pg_catalog.pg_proc p "
            "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
            "WHERE p.proname = 'still_depends' AND p.pronargs = 0"
        )
    ).scalars()
    for schema in list(functions):
        connection.exec_driver_sql(f'DROP FUNCTION "{schema}".still_depends()')


def _counted(table: str) -> str:
    """What names a counted row: its ``id``, else its place. A table without an
    ``id`` must not stop the upgrade that makes the counting function."""
    name = table.rsplit(".", 1)[-1]
    return f"coalesce(pg_catalog.to_jsonb({name}.*) ->> 'id', {name}.ctid::text) AS id"


def write(
    connection: Connection,
    manifests: Sequence[Any],
    own_event_types: Iterable[str] = (),
) -> None:
    """Record every listed module with a schema of its own. Run again at each
    upgrade: the state of a module is left as it is."""
    own = frozenset(own_event_types)
    for manifest in manifests:
        schema = manifest.db_schema
        if not schema or manifest.joins or not _has_schema(connection, schema):
            continue  # nothing of it is here: an upgrade of the kernel alone
        running = [p for p in _kind_parts(manifest) if _exists(connection, p[0])]
        parts = running + [
            p
            for p in (
                *_declared_parts(manifest),
                *_waiting_parts(manifest, manifests, own),
            )
            if _exists(connection, p[0])
        ]
        parts += [("", part) for part in _unsaid(manifest)]
        guarded = sorted(
            {
                where.split(".", 1)[1]
                for where, _ in (*running, *_declared_parts(manifest))
                if where.startswith(f"{schema}.") and _exists(connection, where)
            }
        )
        for statement in install_sql(
            manifest.code, schema, parts=[p for _, p in parts], guarded=guarded
        ):
            connection.exec_driver_sql(
                statement, execution_options={"no_parameters": True}
            )
    _report_unlisted(connection, manifests)


def _report_unlisted(connection: Connection, manifests: Sequence[Any]) -> None:
    """A module lost before this was written has no row: name its schema."""
    listed = {m.db_schema for m in manifests if m.db_schema}
    unlisted = sorted(
        str(name)
        for name in connection.execute(
            text(
                "SELECT nspname FROM pg_catalog.pg_namespace "
                "WHERE nspname LIKE 'mod\\_%'"
            )
        ).scalars()
        if name not in listed
    )
    if unlisted:
        _LOG.warning("schemas no listed module owns: %s", ", ".join(unlisted))
    off = sorted(
        str(name)
        for name in connection.execute(
            text("SELECT module FROM public.module_states WHERE state <> 'on'")
        ).scalars()
        if name in {m.code for m in manifests}
    )
    if off:
        _LOG.warning("listed modules that take no new work: %s", ", ".join(off))


__all__ = ["clear", "write"]
