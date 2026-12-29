"""The link from a plan to a shared network policy.

Revision ID: sap_0003_plan_policy_link
Revises: sap_0002_input_versions
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sap_0003_plan_policy_link"
down_revision = "sap_0002_input_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    at = sa.DateTime(timezone=True)
    op.create_table(
        "plan_policy_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("policy_ref", sa.String(160), nullable=False),
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_policy_links_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_plan_policy_links_tenant_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "plan_id", name="uq_plan_policy_links_plan"),
        schema="mod_serviceaccess",
    )
    name = "mod_serviceaccess.plan_policy_links"
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY plan_policy_links_tenant_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO app_user;")


def downgrade() -> None:
    op.drop_table("plan_policy_links", schema="mod_serviceaccess")
