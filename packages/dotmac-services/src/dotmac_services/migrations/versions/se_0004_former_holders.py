"""Whose a service was before, and until when.

Changes made before this revision are not known and nothing is guessed.

Revision ID: se_0004_former_holders
Revises: se_0003_outage_words
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0004_former_holders"
down_revision = "se_0003_outage_words"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"


def upgrade() -> None:
    op.create_table(
        "service_former_holders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_services_former_holders_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_services_former_holders",
        "service_former_holders",
        ["tenant_id", "service_id", "until"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_services.service_former_holders ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_services.service_former_holders FORCE ROW LEVEL SECURITY;
        CREATE POLICY service_former_holders_tenant_isolation
          ON mod_services.service_former_holders
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_services.service_former_holders TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("service_former_holders", schema=_SCHEMA)
