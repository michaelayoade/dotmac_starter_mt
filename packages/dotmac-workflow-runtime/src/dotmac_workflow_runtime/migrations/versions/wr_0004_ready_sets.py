"""Ready-made sets, their service actors, once per record and trying again.

Revision ID: wr_0004_ready_sets
Revises: wr_0003_rule_versions
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wr_0004_ready_sets"
down_revision = "wr_0003_rule_versions"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workflow"
_TABLE = "automation_set_actors"


def upgrade() -> None:
    for column in (
        sa.Column("once", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("set_code", sa.String(80), nullable=False, server_default=""),
        sa.Column("step_code", sa.String(80), nullable=False, server_default=""),
        sa.Column("step_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agreed_rights", sa.JSON(), nullable=False, server_default="[]"),
    ):
        op.add_column("automation_rules", column, schema=_SCHEMA)
    op.create_index(
        "uq_automation_rules_step",
        "automation_rules",
        ["tenant_id", "set_code", "step_code"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("set_code <> ''"),
    )
    for column in (
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("try_at", sa.DateTime(timezone=True)),
        sa.Column("once_key", sa.String(160)),
    ):
        op.add_column("automation_runs", column, schema=_SCHEMA)
    op.create_unique_constraint(
        "uq_automation_runs_once_key",
        "automation_runs",
        ["tenant_id", "rule_id", "once_key"],
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("set_code", sa.String(80), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "since",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "set_code", name=f"uq_{_TABLE}_set"),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{_TABLE} TO app_user;"
    )


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.drop_constraint("uq_automation_runs_once_key", "automation_runs", schema=_SCHEMA)
    for name in ("once_key", "try_at", "attempts"):
        op.drop_column("automation_runs", name, schema=_SCHEMA)
    op.drop_index(
        "uq_automation_rules_step", table_name="automation_rules", schema=_SCHEMA
    )
    for name in ("agreed_rights", "step_version", "step_code", "set_code", "once"):
        op.drop_column("automation_rules", name, schema=_SCHEMA)
