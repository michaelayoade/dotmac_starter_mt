"""Our kinds of complaint under the regulator's categories.

Revision ID: cr_0010_regulator_categories
Revises: cr_0008_send_floor
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0010_regulator_categories"
down_revision = "cr_0008_send_floor"
branch_labels = None
depends_on = None

_S = "mod_compliance"
_T = "regulator_categories"


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        _T,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("ours", sa.String(120), nullable=False),
        sa.Column("theirs", sa.String(200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=now,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_T}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_T}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "from_day", "ours", name=f"uq_{_T}_day"),
        schema=_S,
    )
    where = f"{_S}.{_T}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_T}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_T, schema=_S)
