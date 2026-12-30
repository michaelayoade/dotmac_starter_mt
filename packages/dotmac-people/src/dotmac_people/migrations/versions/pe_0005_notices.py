"""pe_0005_notices: notice of leaving. The company's own rows under forced row
security; one notice stands for a staff member at a time.

Revision ID: pe_0005_notices
Revises: pe_0004_planning_and_cases
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0005_notices"
down_revision = "pe_0004_planning_and_cases"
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
        "leaving_notices",
        _id("employee_id"),
        _text("given_by", 12),
        _text("how", 12),
        _day("given_on"),
        _day("last_day"),
        _text("why_shorter", 400, False),
        sa.Column("withdrawn_on", sa.Date(), nullable=True),
        sa.Column("taken_on", sa.Date(), nullable=True),
        _to("leaving_notices", "employee_id", "employees"),
        sa.CheckConstraint("last_day >= given_on", name="ck_leaving_notices_dates"),
    )
    op.create_index(
        "uq_leaving_notices_standing",
        "leaving_notices",
        ["tenant_id", "employee_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("withdrawn_on IS NULL AND taken_on IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("leaving_notices", schema=_SCHEMA)
