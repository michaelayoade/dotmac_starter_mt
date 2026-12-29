"""Journals that repeat, each time as a draft.

Revision ID: ac_0016_journal_repeats
Revises: ac_0016_control_figures
Create Date: 2026-12-26

One new table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0016_journal_repeats"
down_revision = "ac_0016_control_figures"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def upgrade() -> None:
    op.create_table(
        "journal_repeats",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("journal_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(50), nullable=False),
        sa.Column("every", sa.String(10), nullable=False),
        sa.Column("first_on", sa.Date(), nullable=False),
        sa.Column("made", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_on", sa.Date(), nullable=False),
        sa.Column("until_on", sa.Date(), nullable=True),
        sa.Column("stopped", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("set_by", sa.String(80), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [
                "mod_accounting.journal_entries.tenant_id",
                "mod_accounting.journal_entries.id",
            ],
            ondelete="RESTRICT",
            name="fk_journal_repeats_journal",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_journal_repeats_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "journal_id", name="uq_journal_repeats_journal"
        ),
        sa.CheckConstraint(
            "every IN ('month','quarter','year')", name="ck_journal_repeats_every"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_accounting.journal_repeats ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_accounting.journal_repeats FORCE ROW LEVEL SECURITY;
        CREATE POLICY journal_repeats_tenant_isolation ON mod_accounting.journal_repeats USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_accounting.journal_repeats TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("journal_repeats", schema=_SCHEMA)
