"""Alembic drafts a kind's table; this reviews the draft before it is written.

In ``env.py``::

    kind_code = context.get_x_argument(as_dictionary=True).get("doctype")
    ... process_revision_directives=draft_review(metadata, kind_code, recorded)

then ``alembic revision --autogenerate -x doctype=<kind>``. The draft keeps only
the kind's schema, gets the statements of the table's rules, and is refused on:
a drop (a renamed column shows as one), a change of type or of what is required,
a described table, a difference in the schema that is not on the list, a
listed line without a class, a line "class wrong" or "database wrong" for the
kind's own table, anything for another table, and a draft of a kind's table
without ``-x doctype``. A relationship is drafted with its keys; one into
another module also gets the line asking for that module's migration step. It
never commits and never
changes the database.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import sqlalchemy as sa
from alembic.autogenerate import renderers
from alembic.operations import ops
from sqlalchemy.engine import Connection

from dotmac_kernel.doctype import (
    checks_of,
    choices_of,
    kind_named,
    outside_links_of,
    protection_sql,
    rules_of,
)
from dotmac_kernel.migrations.difference import (
    CLASS_WRONG,
    CLASSES,
    DATABASE_WRONG,
    compare_with_list,
    differences,
)
from dotmac_kernel.record_secrets import Secret

__all__ = ["DraftRefused", "draft_review", "review_draft"]


class DraftRefused(RuntimeError):
    """Alembic's draft is not one a person should be handed."""


class _Requires(ops.MigrateOperation):
    """The step runs only after what it keys into is there."""

    def __init__(self, names: tuple[str, ...]) -> None:
        self.names = names


@renderers.dispatch_for(_Requires)
def _render_requires(autogen_context: Any, asked: _Requires) -> str:
    autogen_context.imports.add(
        "from dotmac_kernel.migrations.verify import require_prerequisites"
    )
    return f"require_prerequisites(op.get_bind(), {asked.names!r})"


def _leaves(container: Any) -> Iterator[Any]:
    for item in container.ops:
        if isinstance(item, ops.ModifyTableOps):
            yield from _leaves(item)
        else:
            yield item


def _target(item: Any) -> tuple[str, str, str]:
    """``(schema, table, the column, key or index it is about)``."""
    schema = getattr(item, "schema", None)
    table = getattr(item, "table_name", "")
    if isinstance(item, ops.CreateForeignKeyOp):
        schema, table = item.kw.get("source_schema"), item.source_table
    schema = schema or "public"
    if isinstance(item, ops.AlterColumnOp):
        name: str | None = item.column_name
    elif isinstance(item, ops.AddColumnOp):
        name = item.column.name
    elif isinstance(item, ops.DropColumnOp):
        name = item.column_name
    elif isinstance(item, ops.CreateIndexOp | ops.DropIndexOp):
        name = item.index_name
    else:
        name = getattr(item, "constraint_name", None) or ""
    return schema, table, str(name)


def _drops(item: Any) -> bool:
    return isinstance(
        item,
        ops.DropTableOp | ops.DropColumnOp | ops.DropConstraintOp | ops.DropIndexOp,
    )


def _listed(recorded: Iterable[str]) -> set[tuple[str, str]]:
    """``(table, name)`` of every listed line, both names of a renamed one."""
    out: set[tuple[str, str]] = set()
    for line in recorded:
        parts = line.rstrip("\n").split("\t")
        if len(parts) >= 4 and not line.startswith("#"):
            out.update((parts[1], name) for name in parts[3].split(">"))
    return out


def _refuse_wrong(recorded: Iterable[str], tables: set[str]) -> None:
    """Every line has a class, and none of ``tables`` has one that is wrong."""
    for line in recorded:
        if not line.strip() or line.startswith("#"):
            continue
        cls, _, rest = line.partition("\t")
        if cls not in CLASSES:
            raise DraftRefused(f"a listed line has no class: {line[:120]!r}")
        table = rest.partition("\t")[0]
        if table in tables and cls in (CLASS_WRONG, DATABASE_WRONG):
            raise DraftRefused(
                f"{table} has a listed line {cls!r}: correct it before this table "
                "is drafted"
            )


def _widens(item: Any, table: sa.Table | None) -> bool:
    """A choice column made longer, for a longer new value, and nothing else."""
    if not isinstance(item, ops.AlterColumnOp) or table is None:
        return False
    old, new = item.existing_type, item.modify_type
    return (
        item.column_name in choices_of(table)
        and item.modify_nullable is None
        and item.modify_server_default is False
        and item.modify_comment is False
        and isinstance(old, sa.String)
        and isinstance(new, sa.String)
        and (new.length or 0) > (old.length or 0)
    )


def _choices(
    conn: Connection, table: sa.Table, new: set[str]
) -> list[tuple[str, list[str]]]:
    """``(constraint, statements)`` for each new column with a rule of its own,
    and each choice field whose list only grew. A list that lost a value is left as a difference."""
    where = f"{table.schema or 'public'}.{table.name}"
    out = []
    choices = choices_of(table)
    for column, rule in checks_of(table).items():
        name = f"ck_{table.name}_{column}"
        add = f"ALTER TABLE {where} ADD CONSTRAINT {name} CHECK ({rule})"
        if column in new:
            out.append((name, [add]))
            continue
        if column not in choices:
            continue
        held = conn.scalar(
            sa.text(
                "SELECT pg_catalog.pg_get_constraintdef(oid) "
                "FROM pg_catalog.pg_constraint WHERE conname = :n "
                "AND conrelid = pg_catalog.to_regclass(:t)"
            ),
            {"n": name, "t": where},
        )
        old = set(
            re.findall(r"'((?:[^']|'')*)'::(?:character varying|text)", held or "")
        )
        if old and old < {v.replace("'", "''") for v in choices[column]}:
            out.append((name, [f"ALTER TABLE {where} DROP CONSTRAINT {name}", add]))
    return out


def review_draft(
    conn: Connection,
    metadata: sa.MetaData,
    script: Any,
    code: str | None,
    *,
    recorded: Iterable[str],
) -> None:
    """Refuse or complete ``script`` (an ``ops.MigrationScript``) in place."""
    recorded = tuple(recorded)
    tables = {(t.schema or "public", t.name): t for t in metadata.tables.values()}
    upgrade = script.upgrade_ops
    items = list(_leaves(upgrade))
    if code is None:
        # What the list already says is left out; anything else on a table
        # with a wrong line is refused.
        listed = _listed(recorded)

        def new(item: Any) -> bool:
            schema, name, what = _target(item)
            return (f"{schema}.{name}", what) not in listed

        items = [item for item in items if new(item)]
        _refuse_wrong(recorded, {f"{s}.{t}" for s, t, _ in map(_target, items)})
        upgrade.ops[:] = items
        if script.downgrade_ops is not None:
            downgrade = script.downgrade_ops
            downgrade.ops[:] = [i for i in _leaves(downgrade) if new(i)]
        for item in items:
            schema, name, _ = _target(item)
            table = tables.get((schema, name))
            rules = None if table is None else rules_of(table)
            if rules is not None and not rules.drafted:
                raise DraftRefused(f"{schema}.{name} is described only: never drafted")
            if rules is not None:
                raise DraftRefused(
                    f"{schema}.{name} has declared rules: draft with -x doctype=<kind>"
                )
        return
    declared = kind_named(code)
    if declared is None:
        raise DraftRefused(f"no kind {code!r} is declared")
    scope = declared[1].schema or "public"
    listed = _listed(recorded)
    own = f"{scope}.{declared[1].name}"
    _refuse_wrong(recorded, {own})
    keep: list[Any] = []
    # Drops first: a rename is an add and a drop, and the drop is the fault.
    for item in sorted(items, key=lambda i: not _drops(i)):
        schema, name, what = _target(item)
        if schema != scope:
            continue
        table = tables.get((schema, name))
        rules = None if table is None else rules_of(table)
        if rules is not None and not rules.drafted:
            raise DraftRefused(f"{schema}.{name} is described only: never drafted")
        if (f"{schema}.{name}", what) in listed or (
            isinstance(item, ops.DropTableOp) and (f"{schema}.{name}", "") in listed
        ):
            continue
        if _drops(item):
            raise DraftRefused(
                f"the draft never drops ({schema}.{name} {what}); a renamed column "
                "shows as a drop and loses its data"
            )
        if isinstance(item, ops.AlterColumnOp) and not (
            f"{schema}.{name}" == own and _widens(item, table)
        ):
            raise DraftRefused(
                f"{schema}.{name}.{what}: a change of kind, requirement or default "
                "is written by hand with its own fill rule"
            )
        if (
            isinstance(item, ops.AddColumnOp)
            and not item.column.nullable
            and item.column.server_default is None
        ):
            raise DraftRefused(
                f"{schema}.{name}.{what}: a required column needs a fill rule"
            )
        if f"{schema}.{name}" != own:
            raise DraftRefused(f"{schema}.{name} is not the table of kind {code!r}")
        keep.append(item)

    existing = sa.inspect(conn)
    present = [
        table
        for (schema, name), table in tables.items()
        if schema == scope and existing.has_table(name, schema=table.schema)
    ]
    added = {(f"{s}.{t}", n) for s, t, n in map(_target, keep)}
    # A choice field's check is not something Alembic drafts.
    mine = tables.get((scope, declared[1].name))
    if mine is not None and mine in present:
        columns = {i.column.name for i in keep if isinstance(i, ops.AddColumnOp)}
        for constraint, statements in _choices(conn, mine, columns):
            keep.extend(ops.ExecuteSQLOp(text) for text in statements)
            added.add((own, constraint))
    unlisted, _ = compare_with_list(differences(conn, present), recorded)
    unlisted = [line for line in unlisted if (line.table, line.name) not in added]
    if unlisted:
        shown = "\n".join(str(line) for line in unlisted[:20])
        raise DraftRefused(
            f"{len(unlisted)} difference(s) in {scope} not on the list:\n{shown}"
        )

    for item in list(keep):
        if isinstance(item, ops.CreateTableOp):
            table = tables[item.schema or "public", item.table_name]
            item.info = {}  # declarations live in the class, not in the file
            keep.extend(ops.ExecuteSQLOp(text) for text in protection_sql(table))
    sealed = False
    for item in keep:
        # the file says text: sealing is the program's, not the database's
        made_here = (
            item.columns
            if isinstance(item, ops.CreateTableOp)
            else [item.column]
            if isinstance(item, ops.AddColumnOp)
            else []
        )
        for column in made_here:
            if isinstance(column, sa.Column) and isinstance(column.type, Secret):
                column.type = sa.Text()
                sealed = True
    if keep:
        needs = [link.prerequisite for link in outside_links_of(declared[1]).values()]
        if declared[0].extends:
            needs.append(declared[0].extends.prerequisite)
        if sealed:
            needs.append("app_key_guard.v1")
        if needs:
            keep.insert(0, _Requires(tuple(dict.fromkeys(needs))))
    upgrade.ops[:] = keep
    if script.downgrade_ops is not None:
        downgrade = script.downgrade_ops
        created = {
            (_target(i)[0], _target(i)[1])
            for i in keep
            if isinstance(i, ops.CreateTableOp)
        }
        downgrade.ops[:] = [i for i in _leaves(downgrade) if _target(i)[:2] in created]


def draft_review(
    metadata: sa.MetaData, code: str | None, recorded: Iterable[str]
) -> Callable[[Any, Any, list[Any]], None]:
    """Alembic's ``process_revision_directives``."""
    recorded = tuple(recorded)

    def review(context: Any, revision: Any, directives: list[Any]) -> None:
        for script in directives:
            review_draft(context.connection, metadata, script, code, recorded=recorded)

    return review
