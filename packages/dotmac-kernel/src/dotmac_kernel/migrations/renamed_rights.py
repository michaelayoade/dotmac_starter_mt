"""A right gets a new name: carry it everywhere a name is kept, one to one.

Call `carry_rights` in the migration of the release that renames, and again with
``back=True`` in its downgrade. All organisations at once, so it runs only as a
role that passes row security. It refuses where a known place holds both names
(two rights would become one, and somebody would gain), where a new name is
stored anywhere else, and afterwards when an old name is left in any column of a
type that can hold one, naming the columns. A column this role cannot read stops
it too. A known place that holds only the new name is left:
an earlier step of the same upgrade may have written it from today's code. History and queues
keep the old names; code that reads a queue answers them for one version.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Final

from alembic import op
from dotmac_kernel.migrations.row_security import role_check

_KEY: Final = re.compile(r"[a-z0-9_]+")
_NAME: Final = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)+")

#: (table, column, a JSON list of names)
PLACES: Final = (
    ("public.role_rights", "code", False),
    ("public.machine_credentials", "scopes", True),
    ("mod_workflow.automation_rules", "agreed_rights", True),
    ("mod_accounting.money_findings_solved", "solver_right", False),
    ("mod_accounting.money_exceptions", "solver_right", False),
    ("mod_customers.customer_risks", "right_code", False),
    ("mod_party.party_openers", "change_right", False),
)

#: Tables that say what happened or wait to be run: never rewritten.
KEPT: Final = (
    "audit_events",
    "platform_audit_events",
    "outbox_events",
    "platform_outbox_events",
    "idempotency_records",
    "platform_idempotency_records",
    "task_runs",
    "platform_task_runs",
    "domain_setting_history",
)

#: Types that cannot hold a right's name. Every other type is read, so a type
#: nobody thought of is searched rather than missed.
_NEVER: Final = (
    "bool",
    "int2",
    "int4",
    "int8",
    "float4",
    "float8",
    "numeric",
    "money",
    "uuid",
    "date",
    "time",
    "timetz",
    "timestamp",
    "timestamptz",
    "interval",
    "bytea",
    "inet",
    "cidr",
    "macaddr",
    "oid",
    "xid",
    "bit",
    "varbit",
)


def _pattern(names: list[str]) -> str:
    """One of ``names`` as a whole name."""
    return (
        "(^|[^a-z0-9_.])("
        + "|".join(name.replace(".", r"\.") for name in names)
        + ")($|[^a-z0-9_.])"
    )


def _stored(names: list[str], said: str, *, beside: bool = False) -> str:
    """Raise with every column that holds one of ``names``; ``beside``: every
    column but the known places."""
    pattern = _pattern(names)
    kept = ", ".join(f"'{name}'" for name in KEPT)
    never = ", ".join(f"'{name}'" for name in _NEVER)
    known = ", ".join(f"'{table}.{column}'" for table, column, _ in PLACES)
    other = (
        "\n      AND n.nspname || '.' || c.relname || '.' || a.attname"
        f"\n          NOT IN ({known})"
        if beside
        else ""
    )
    # every name is checked by `statement` before it gets here
    return f"""
  found := '';
  unseen := '';
  FOR place IN
    SELECT n.nspname AS table_schema, c.relname AS table_name,
           a.attname AS column_name,
           has_schema_privilege(n.oid, 'USAGE')
             AND has_column_privilege(c.oid, a.attnum, 'SELECT') AS readable
    FROM pg_catalog.pg_attribute a
    JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_catalog.pg_type y ON y.oid = a.atttypid
    LEFT JOIN pg_catalog.pg_type item ON item.oid = y.typelem AND y.typcategory = 'A'
    WHERE c.relkind IN ('r', 'p', 'f') AND NOT c.relispartition
      AND a.attnum > 0 AND NOT a.attisdropped
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname !~ '^pg_(toast|temp)'
      AND c.relname NOT IN ({kept})
      AND COALESCE(item.typname, y.typname) NOT IN ({never}){other}
  LOOP
    IF NOT place.readable THEN
      unseen := unseen || ' ' || place.table_schema || '.' || place.table_name
                || '.' || place.column_name;
      CONTINUE;
    END IF;
    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.%I WHERE %I::text ~ $1)',
                   place.table_schema, place.table_name, place.column_name)
      INTO hit USING '{pattern}';
    IF hit THEN
      found := found || ' ' || place.table_schema || '.' || place.table_name
               || '.' || place.column_name;
    END IF;
  END LOOP;
  IF unseen <> '' THEN
    RAISE EXCEPTION 'renamed rights: cannot be read, so cannot be checked:%', unseen;
  END IF;
  IF found <> '' THEN
    RAISE EXCEPTION '{said}:%', found;
  END IF;
"""  # noqa: S608


def _both(old: str, new: str) -> str:
    """Raise where one known place already holds both names."""
    said = []
    for table, column, _ in PLACES:
        has = f"EXISTS (SELECT 1 FROM {table} WHERE {column}::text ~ "  # noqa: S608
        said.append(
            f"  IF to_regclass('{table}') IS NOT NULL THEN\n"
            f"    EXECUTE $q$SELECT {has}'{_pattern([old])}') "
            f"AND {has}'{_pattern([new])}')$q$ INTO hit;\n"
            "    IF hit THEN\n"
            "      RAISE EXCEPTION 'renamed rights: old and new both stored: "
            f"{table}.{column}';\n"
            "    END IF;\n"
            "  END IF;\n"
        )
    return "".join(said)


def _carried(old: str, new: str) -> str:
    said = []
    for table, column, listed in PLACES:
        if listed:
            change = (
                f"UPDATE {table} AS t SET {column} = (SELECT json_agg("  # noqa: S608
                f"CASE WHEN e.v = '{old}' THEN '{new}' ELSE e.v END ORDER BY e.n) "
                f"FROM json_array_elements_text(t.{column}::json) "
                f"WITH ORDINALITY AS e(v, n)) "
                f"WHERE t.{column}::text LIKE '%\"{old}\"%'"
            )
        else:
            change = f"UPDATE {table} SET {column} = '{new}' WHERE {column} = '{old}'"  # noqa: S608
        said.append(
            f"  IF to_regclass('{table}') IS NOT NULL THEN\n"
            f"    EXECUTE $q${change}$q$;\n"
            "  END IF;\n"
        )
    return "".join(said)


def statement(renames: Mapping[str, str], *, back: bool = False) -> str:
    """The one block `carry_rights` runs: it works offline too."""
    if not renames:
        raise ValueError("renamed rights: nothing to rename")
    names = [*renames, *renames.values()]
    if not all(_NAME.fullmatch(name) for name in names):
        raise ValueError("renamed rights: a name is not a right's code")
    if len(set(names)) != len(names):
        raise ValueError("renamed rights: one old name to one new name, each once")
    pairs = {new: old for old, new in renames.items()} if back else dict(renames)
    return (
        "DO $renamed$\nDECLARE place record; hit boolean; found text; unseen text;\nBEGIN"
        + role_check("renamed rights")
        + "".join(_both(old, new) for old, new in pairs.items())
        + _stored(
            sorted(pairs.values()),
            "renamed rights: a new name is in use",
            beside=True,
        )
        + "".join(_carried(old, new) for old, new in pairs.items())
        + _stored(sorted(pairs), "renamed rights: an old name is left")
        + "END\n$renamed$"
    )


def carry_rights(renames: Mapping[str, str], *, back: bool = False) -> None:
    op.execute(statement(renames, back=back))


def carry_settings(keys: Collection[str], *, old: str, new: str) -> None:
    """``keys`` belong to module ``new`` now: every organisation's value moves.
    A key already kept under ``new`` fails the unique rule, so nothing doubles.
    The step asks `require_every_organisation` first; ``old`` and ``new`` change
    places in its downgrade."""
    for name in (old, new, *keys):
        if not _KEY.fullmatch(name):
            raise ValueError(f"not a plain name: {name!r}")
    if not keys:
        raise ValueError("name the settings that move")
    listed = ", ".join(f"'{key}'" for key in keys)
    op.execute(
        f"UPDATE public.domain_settings SET domain = '{new}' "  # noqa: S608
        f"WHERE domain = '{old}' AND key IN ({listed})"
    )


__all__ = ["KEPT", "PLACES", "carry_rights", "carry_settings", "statement"]
