"""What came of each month of each service's use.

Revision ID: ur_0004_months
Revises: ur_0003_allowance_end
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0004_months"
down_revision = "ur_0003_allowance_end"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage_rate"
_TABLE = "usage_months"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid()),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("uncharged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("detail", sa.String(120)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_months_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "service_id", "period_start", name="uq_usage_months_month"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_usage_months_uncharged",
        _TABLE,
        ["tenant_id", "uncharged", "period_start"],
        schema=_SCHEMA,
    )
    name = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {name} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
