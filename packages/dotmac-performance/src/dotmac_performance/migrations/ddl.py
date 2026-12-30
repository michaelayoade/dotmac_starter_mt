"""The shapes the ``pf`` revisions share. A released revision's tables never
change; neither may what these functions write for it."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

SCHEMA = "mod_perf"
#: Tables of other lineages the keys below point to.
PARTIES = "public.parties"
EMPLOYEES = "mod_people.employees"
DEPARTMENTS = "mod_people.departments"
JOB_TITLES = "mod_people.designations"


def column(name: str, kind: Any, *, null: bool = False, default: Any = None) -> Any:
    return sa.Column(name, kind, nullable=null, server_default=default)


def amount(name: str, *, null: bool = False) -> Any:
    return column(name, sa.Numeric(20, 6), null=null)


def percent(name: str, *, null: bool = False) -> Any:
    return column(name, sa.Numeric(9, 4), null=null)


def flag(name: str, default: bool) -> Any:
    return column(name, sa.Boolean(), default=sa.true() if default else sa.false())


def one_of(table: str, name: str, *values: str) -> sa.CheckConstraint:
    listed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{name} IN ({listed})", name=f"ck_{table}_{name}")


def check(table: str, name: str, rule: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(rule, name=f"ck_{table}_{name}")


def table(
    name: str,
    *items: Any,
    keys: tuple[tuple[str, str], ...] = (),
    writes: str = "SELECT, INSERT, UPDATE, DELETE",
) -> None:
    """One table of an organisation's rows under forced row security. ``keys``
    are ``(column, table it points to)``; ``writes`` is what the program's login
    may do."""
    stamps = [
        column(stamp, sa.DateTime(timezone=True), default=sa.text("now()"))
        for stamp in ("created_at", "updated_at")
    ]
    links = []
    for held, to in keys:
        target = to if "." in to else f"{SCHEMA}.{to}"
        links.append(
            sa.ForeignKeyConstraint(
                ["tenant_id", held],
                [f"{target}.tenant_id", f"{target}.id"],
                name=f"fk_{name}_{held}",
                ondelete="RESTRICT",
            )
        )
    op.create_table(
        name,
        column("id", sa.Uuid()),
        column("tenant_id", sa.Uuid()),
        *stamps,
        *items,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        *links,
        schema=SCHEMA,
    )
    for held, _ in keys:
        op.create_index(f"ix_{name}_{held}", name, ["tenant_id", held], schema=SCHEMA)
    where = f"{SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT {writes} ON {where} TO app_user")


def drop(*names: str) -> None:
    for name in names:
        op.drop_table(name, schema=SCHEMA)
