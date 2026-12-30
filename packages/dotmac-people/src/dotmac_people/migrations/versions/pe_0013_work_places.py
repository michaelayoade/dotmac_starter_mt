"""pe_0013_work_places: where people work, under forced row security, who works
there, and how far outside a check was.

Revision ID: pe_0013_work_places
Revises: pe_0012_company_events
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0013_work_places"
down_revision = "pe_0012_company_events"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_people"


def _id(name: str, needed: bool = True) -> Any:
    return sa.Column(name, sa.Uuid(), nullable=not needed)


def _text(name: str, length: int | None, needed: bool = True) -> Any:
    held = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, held, nullable=not needed)


def _day(name: str) -> Any:
    return sa.Column(name, sa.Date(), nullable=False)


def _moment(name: str) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _to(table: str, column: str, target: str) -> Any:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


def _create(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        *parts,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _create(
        "work_places",
        _text("name", 160),
        _text("position", 40, False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column("employees", sa.Column("work_place_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_employees_work_place",
        "employees",
        "work_places",
        ["tenant_id", "work_place_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    for name in ("came_away_metres", "left_away_metres"):
        op.add_column("attendance_days", sa.Column(name, sa.Integer()), schema=_SCHEMA)


def downgrade() -> None:
    for name in ("left_away_metres", "came_away_metres"):
        op.drop_column("attendance_days", name, schema=_SCHEMA)
    op.drop_constraint(
        "fk_employees_work_place", "employees", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column("employees", "work_place_id", schema=_SCHEMA)
    op.drop_table("work_places", schema=_SCHEMA)
