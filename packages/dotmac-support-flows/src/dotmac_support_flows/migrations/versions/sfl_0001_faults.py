"""Keep what the ticket wiring could not send, to try it again.

Revision ID: sfl_0001_faults
Revises: (lineage root)
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sfl_0001_faults"
down_revision = None
branch_labels = ("support_flows",)

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_supportflows"
_TABLE = f"{_SCHEMA}.flow_faults"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {_SCHEMA};")
    op.execute(f"GRANT USAGE ON SCHEMA {_SCHEMA} TO app_user;")
    op.create_table(
        "flow_faults",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(120), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_try_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("given_up", sa.Boolean(), nullable=False),
        sa.Column("busy_since", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_flow_faults_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_flow_faults_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "key", name="uq_flow_faults_tenant_key"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_flow_faults_due",
        "flow_faults",
        ["tenant_id", "given_up", "next_try_at"],
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY flow_faults_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user;")


def downgrade() -> None:
    op.drop_table("flow_faults", schema=_SCHEMA)
