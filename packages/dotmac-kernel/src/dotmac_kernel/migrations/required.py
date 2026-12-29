"""Make a field required in a later release without losing or inventing a row.

A revision calls :func:`make_required`: empty rows take the module's own fill
rule, and if any is still empty nothing changes and the refusal names the release
to stop at. A module without a fill rule also lists :func:`required_question`, so
the upgrade check says the same before anything is touched.
"""

from __future__ import annotations

import re

from sqlalchemy import text
from sqlalchemy.engine import Connection

from dotmac_kernel.migrations.upgrade_check import Question

__all__ = ["RequiredError", "make_required", "required_question"]

_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class RequiredError(RuntimeError):
    """Rows would stay empty; nothing was made required."""


def _checked(table: str, column: str) -> None:
    for part in (*table.split(".", 1), column):
        if not _NAME.fullmatch(part):
            raise ValueError(f"not a plain database name: {part!r}")


def make_required(
    connection: Connection,
    table: str,
    column: str,
    *,
    stop_at: str,
    fill: str = "",
) -> None:
    """Fill the empty rows of ``table.column`` with ``fill`` and require it.

    ``fill`` is the module's own SQL expression over the row. ``stop_at`` is the
    release in which a person can still give the missing values. The rows of
    every tenant count: a login that row security would filter fails here.
    """
    _checked(table, column)
    connection.execute(text("SET LOCAL row_security = off"))
    if fill:
        connection.execute(
            text(f"UPDATE {table} SET {column} = ({fill}) WHERE {column} IS NULL")  # noqa: S608 -- checked names, the module's own rule
        )
    empty = connection.execute(
        text(f"SELECT count(*) FROM {table} WHERE {column} IS NULL")  # noqa: S608 -- checked names
    ).scalar_one()
    if empty:
        raise RequiredError(
            f"{table}.{column}: {empty} record(s) have no value. Run release "
            f"{stop_at}, give them one there, then upgrade again."
        )
    connection.execute(text(f"ALTER TABLE {table} ALTER COLUMN {column} SET NOT NULL"))
    connection.execute(text("SET LOCAL row_security = on"))


def required_question(
    rule: str, revision: str, table: str, column: str, *, stop_at: str
) -> Question:
    """What the upgrade check asks before ``revision``, when nothing fills.

    It reads the row as JSON, so it also answers before the column exists (a
    database that skips releases): every row is then empty. ``table`` needs an
    ``id`` column.
    """
    _checked(table, column)
    return Question(
        rule,
        revision,
        f"{table}.{column} becomes required: give every record a value in "
        f"release {stop_at} first",
        f"SELECT id FROM {table} AS r "  # noqa: S608 -- checked names
        f"WHERE pg_catalog.to_jsonb(r) ->> '{column}' IS NULL",
        only_if=f"SELECT pg_catalog.to_regclass('{table}') IS NOT NULL",
    )
