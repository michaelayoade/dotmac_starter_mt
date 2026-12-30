"""A plain write to a recorded table, the way a case may make one.

The audit refuses an INSERT, UPDATE or DELETE on a recorded table that does not
go through the ORM, one object each (``UnrecordedWriteError``), once that
table's module is loaded. A case still needs such writes: a row that stands
before the case begins, what somebody else did meanwhile, or a statement the
database itself has to refuse. ``write_past_the_orm`` runs the statement on the
driver's own cursor, in the same connection and transaction, so SQLAlchemy's
listeners don't see it and no audit line is written. Never for the code under
test."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session


def write_past_the_orm(
    db: sa.Connection | Session,
    statement: Any,
    params: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
) -> SimpleNamespace:
    """Runs ``statement`` and answers its ``rowcount``. What the database
    refuses is raised as SQLAlchemy raises it (``DBAPIError``, ``.orig``)."""
    connection = db.connection() if isinstance(db, Session) else db
    if not connection.in_transaction():  # or a later commit() would do nothing
        connection.begin()
    dialect = connection.dialect
    schemas = connection.get_execution_options().get("schema_translate_map")
    compiled: Any = statement.compile(
        dialect=dialect,
        schema_translate_map=schemas,
        render_schema_translate=schemas is not None,
    )
    rows = params if isinstance(params, list) else [params or {}]
    found = 0
    cursor = connection.connection.cursor()
    try:
        for row in rows:
            values = compiled.construct_params(dict(row), escape_names=False)
            _fill_defaults(compiled, values)
            for name, convert in compiled._bind_processors.items():
                if name in values:
                    values[name] = convert(values[name])
            escaped = compiled.escaped_bind_names or {}
            sent: Any = (
                tuple(values[name] for name in compiled.positiontup)
                if compiled.positional
                else {escaped.get(name, name): value for name, value in values.items()}
            )
            try:
                cursor.execute(str(compiled), sent)
            except dialect.loaded_dbapi.Error as error:
                raise sa.exc.DBAPIError.instance(
                    str(compiled),
                    sent,
                    error,
                    dialect.loaded_dbapi.Error,
                    dialect=dialect,
                ) from error
            found += cursor.rowcount
    finally:
        cursor.close()
    return SimpleNamespace(rowcount=found)


def _fill_defaults(compiled: Any, values: dict[str, Any]) -> None:
    """A column default written in Python, which only SQLAlchemy's own run
    would fill in."""
    for column in getattr(compiled, "insert_prefetch", None) or ():
        _fill(column.default, column.key, values)
    for column in getattr(compiled, "update_prefetch", None) or ():
        _fill(column.onupdate, column.key, values)


def _fill(default: Any, key: str, values: dict[str, Any]) -> None:
    if default is None or values.get(key) is not None:
        return
    values[key] = default.arg(None) if default.is_callable else default.arg
