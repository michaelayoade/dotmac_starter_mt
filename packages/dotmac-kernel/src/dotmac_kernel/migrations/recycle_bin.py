"""The one way a migration makes a table's rows deletable.

The two marker columns and the policy that hides marked rows come together, so a
module cannot have one without the other. The table must already have row
security enabled with its tenant policy; a restrictive policy alone would hide
every row.
"""

from __future__ import annotations

import re
from typing import Final

import sqlalchemy as sa

from alembic import op
from dotmac_kernel.recycle_bin import (
    HIDE_DELETED,
    follow_condition,
    follow_policy_name,
)

_NAME: Final = re.compile(r"^[a-z_][a-z0-9_]{0,49}$")


def _qualified(table: str, schema: str) -> str:
    for name in (table, schema):
        if not _NAME.fullmatch(name):
            raise ValueError(f"not a plain identifier: {name!r}")
    return f"{schema}.{table}"


def _require_row_security(qualified: str) -> None:
    op.execute(
        # Both names are plain identifiers, checked above.
        "DO $$ BEGIN IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid = "  # noqa: S608
        f"'{qualified}'::regclass) THEN RAISE EXCEPTION "
        f"'{qualified} has no row security'; END IF; END $$;"
    )


def add_deletion_marks(table: str, *, schema: str) -> None:
    qualified = _qualified(table, schema)
    _require_row_security(qualified)
    op.add_column(
        table,
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema=schema,
    )
    op.add_column(
        table, sa.Column("bin_entry_id", sa.Uuid(), nullable=True), schema=schema
    )
    op.execute(
        f"CREATE POLICY {table}_hide_deleted ON {qualified} "
        f"AS RESTRICTIVE USING {HIDE_DELETED};"
    )


def remove_deletion_marks(table: str, *, schema: str) -> None:
    """Deleted rows become visible again as columns and policy go."""
    qualified = _qualified(table, schema)
    op.execute(f"DROP POLICY {table}_hide_deleted ON {qualified};")
    op.drop_column(table, "bin_entry_id", schema=schema)
    op.drop_column(table, "deleted_at", schema=schema)


def add_follow_policy(table: str, *, schema: str, column: str, parent: str) -> None:
    """Rows of `table` show, and may be written, only while the row of `parent`
    named by `column` shows: a deleted record hides its children and refuses new
    ones. `parent` is a table of the same schema that has deletion marks."""
    qualified = _qualified(table, schema)
    parent_name = _qualified(parent, schema)
    _qualified(column, schema)
    _require_row_security(qualified)
    condition = follow_condition(table, column, parent_name)
    op.execute(
        # Every name is a plain identifier, checked above.
        f"CREATE POLICY {follow_policy_name(table, column)} ON {qualified} "
        f"AS RESTRICTIVE USING ({condition});"
    )


def remove_follow_policy(table: str, *, schema: str, column: str) -> None:
    qualified = _qualified(table, schema)
    _qualified(column, schema)
    op.execute(f"DROP POLICY {follow_policy_name(table, column)} ON {qualified};")


__all__ = [
    "add_deletion_marks",
    "add_follow_policy",
    "remove_deletion_marks",
    "remove_follow_policy",
]


def _declare(
    record: tuple[str, str],
    schema: str,
    table: str,
    column: str,
    step: int,
    via: tuple[str, str] | None = None,
) -> None:
    via_sql = f"'{via[0]}', '{via[1]}'" if via else "NULL, NULL"
    # Every value is a plain identifier or empty, checked by the callers.
    op.execute(
        "INSERT INTO public.record_removal_tables VALUES "  # noqa: S608
        f"('{record[0]}', '{record[1]}', '{schema}', '{table}', '{column}', "
        f"{via_sql}, {step});"
    )


def _grant_removal(schema: str, tables: tuple[str, ...]) -> None:
    op.execute(f"GRANT USAGE ON SCHEMA {schema} TO app_admin;")
    for table in tables:
        op.execute(f"GRANT SELECT, DELETE ON {schema}.{table} TO app_admin;")


def declare_removal(
    record_table: str,
    *,
    schema: str,
    children: tuple[tuple[str, str], ...] = (),
    number: str | None = None,
) -> None:
    """Name what goes with a record of this table when it is removed for good,
    as (table, column holding the record's id), in the order to delete them.
    Needs ``record_removal.v1``. An append-only trigger on a child must let the
    delete through: ``current_user = 'app_admin'``, ``pg_trigger_depth() = 1``
    and a non-empty ``app.removing_record``. ``number`` names the column whose
    value the removal's audit line carries; it must never be free text."""
    _qualified(record_table, schema)
    for table, column in children:
        _qualified(table, schema)
        _qualified(column, schema)
    record = (schema, record_table)
    _declare(record, "", "", "", 0)
    if number is not None:
        _qualified(number, schema)
        op.execute(
            "UPDATE public.record_removal_tables "  # noqa: S608
            f"SET number_column = '{number}' WHERE record_schema = '{schema}' "
            f"AND record_table = '{record_table}' AND child_table = '';"
        )
    for step, (table, column) in enumerate(children, 1):
        _declare(record, schema, table, column, step)
    _grant_removal(schema, (record_table, *(table for table, _ in children)))


def declare_subject_rows(
    table: str,
    *,
    schema: str,
    column: str,
    step: int,
    via: tuple[str, str] | None = None,
) -> None:
    """For a module that keeps rows about records it does not own: they go when
    the record is removed. ``column`` holds the record's id, or, with ``via``
    as (table, column), the id of a row of that table which holds it."""
    _qualified(table, schema)
    for name in (column, *(via or ())):
        _qualified(name, schema)
    _declare(("", ""), schema, table, column, step, via)
    _grant_removal(schema, (table, *((via[0],) if via else ())))


def withdraw_removal(*, schema: str, record_table: str) -> None:
    _qualified(record_table, schema)
    op.execute(
        "DELETE FROM public.record_removal_tables "  # noqa: S608
        f"WHERE record_schema = '{schema}' AND record_table = '{record_table}';"
    )


def withdraw_subject_rows(*, schema: str) -> None:
    _qualified("x", schema)
    op.execute(
        "DELETE FROM public.record_removal_tables "  # noqa: S608
        f"WHERE record_schema = '' AND child_schema = '{schema}';"
    )


def register_removal_guard(function: str, *, schema: str) -> None:
    """``schema.function(tenant uuid, entry uuid, record uuid, ids uuid[])``
    answers for the bin before a record is deleted. It returns one row
    ``(refusal text, action text, entity_type text, entity_id text,
    actor uuid)``; a NULL refusal allows the removal and the rest makes its
    audit line. ``ids`` is the record and its own rows. Without a registered
    function nothing is removed. Needs ``record_removal.v1``."""
    _qualified(function, schema)
    op.execute(f"GRANT USAGE ON SCHEMA {schema} TO app_admin;")
    op.execute(
        "INSERT INTO public.record_removal_guards VALUES "  # noqa: S608
        f"('{schema}', '{function}');"
    )


def withdraw_removal_guard(function: str, *, schema: str) -> None:
    _qualified(function, schema)
    op.execute(
        "DELETE FROM public.record_removal_guards "  # noqa: S608
        f"WHERE guard_schema = '{schema}' AND guard_function = '{function}';"
    )
