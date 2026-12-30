"""The check for a choice declared on an existing text column.

The database refuses a value outside the list on every new or changed row from
then on. Old rows are not looked at and never changed: they stay readable, and
the upgrade counts them.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

_NAME = re.compile(r"[a-z][a-z0-9_]*")
_log = logging.getLogger("alembic.runtime.migration")


def _names(*names: str) -> None:
    if not all(_NAME.fullmatch(name) for name in names):
        raise ValueError(f"not plain names: {names}")


def check_new_rows(
    bind: Any, *, schema: str, table: str, column: str, values: Sequence[str]
) -> int:
    """Add the check and return how many old rows hold another value."""
    _names(schema, table, column, *values)
    listed = ", ".join(f"'{value}'" for value in values)
    outside = bind.execute(
        sa.text(
            f"SELECT count(*) FROM {schema}.{table} "  # noqa: S608 - names checked
            f"WHERE {column} NOT IN ({listed})"
        )
    ).scalar_one()
    bind.execute(
        sa.text(
            f"ALTER TABLE {schema}.{table} ADD CONSTRAINT ck_{table}_{column} "
            f"CHECK ({column} IN ({listed})) NOT VALID"
        )
    )
    if outside:
        _log.warning(
            "%s.%s.%s: %d old rows hold a value outside the list; left as they are",
            schema,
            table,
            column,
            outside,
        )
    return int(outside)


def drop_check(bind: Any, *, schema: str, table: str, column: str) -> None:
    _names(schema, table, column)
    bind.execute(
        sa.text(
            f"ALTER TABLE {schema}.{table} DROP CONSTRAINT IF EXISTS "
            f"ck_{table}_{column}"
        )
    )


__all__ = ["check_new_rows", "drop_check"]
