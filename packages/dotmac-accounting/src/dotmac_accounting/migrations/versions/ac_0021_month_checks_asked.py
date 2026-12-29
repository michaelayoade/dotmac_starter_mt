"""What a month was asked to check is remembered.

Revision ID: ac_0021_month_checks_asked
Revises: ac_0020_budget_approvals
Create Date: 2026-12-27

One new table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0021_month_checks_asked"
down_revision = "ac_0020_budget_approvals"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_NAME = "month_checks_asked"


def upgrade() -> None:
    op.create_table(
        _NAME,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("level", sa.String(8), nullable=False),
        sa.Column("asked_by", sa.String(80), nullable=False),
        sa.Column("set_by", sa.String(200), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("stopped_by", sa.String(80)),
        sa.Column("stop_reason", sa.String(400)),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_NAME}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "code", name=f"uq_{_NAME}_code"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_NAME}"
    op.execute(
        f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;"
        f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;"
        f"CREATE POLICY {_NAME}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;"
    )


def downgrade() -> None:
    op.drop_table(_NAME, schema=_SCHEMA)
