"""Tenant and Party scoped staff table column preferences.

Revision ID: a005_table_column_preferences
Revises: a004_backfill_capability_grants
Create Date: 2026-12-14
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "a005_table_column_preferences"
down_revision = "a004_backfill_capability_grants"
branch_labels = None
depends_on = None

_TABLE = "table_column_preferences"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("table_key", sa.String(120), nullable=False),
        sa.Column("visible_columns", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="CASCADE",
            name="fk_table_column_preferences_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_table_column_preferences_tenant_party",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "party_id",
            "table_key",
            name="uq_table_column_preferences_owner_table",
        ),
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = app_current_tenant_id()) "
        "WITH CHECK (tenant_id = app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user;")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO platform_api;")


def downgrade() -> None:
    if os.getenv("DOTMAC_ALLOW_DESTRUCTIVE_TABLE_PREFERENCES_DOWNGRADE") != "1":
        raise RuntimeError(
            "refusing destructive downgrade: dropping table_column_preferences "
            "deletes every staff user's saved table choices. Set "
            "DOTMAC_ALLOW_DESTRUCTIVE_TABLE_PREFERENCES_DOWNGRADE=1 only "
            "under an approved operator runbook."
        )
    op.execute(f"DROP POLICY IF EXISTS {_TABLE}_tenant_isolation ON {_TABLE};")
    op.drop_table(_TABLE)
