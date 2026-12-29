"""What was still open when a month was closed.

Revision ID: ac_0017_month_left_open
Revises: ac_0016_journal_repeats
Create Date: 2026-12-26

One new table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0017_month_left_open"
down_revision = "ac_0016_journal_repeats"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def upgrade() -> None:
    op.create_table(
        "month_left_open",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("period_id", sa.Uuid(), nullable=False),
        sa.Column("what", sa.String(120), nullable=False),
        sa.Column("item", sa.String(400), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [
                "mod_accounting.fiscal_periods.tenant_id",
                "mod_accounting.fiscal_periods.id",
            ],
            ondelete="RESTRICT",
            name="fk_month_left_open_period",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_month_left_open_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_month_left_open_period",
        "month_left_open",
        ["tenant_id", "period_id"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_accounting.month_left_open ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_accounting.month_left_open FORCE ROW LEVEL SECURITY;
        CREATE POLICY month_left_open_tenant_isolation ON mod_accounting.month_left_open USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_accounting.month_left_open TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("month_left_open", schema=_SCHEMA)
