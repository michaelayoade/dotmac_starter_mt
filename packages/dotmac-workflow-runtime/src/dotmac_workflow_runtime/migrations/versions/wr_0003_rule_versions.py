"""Rule versions, publishing, time of day and values before a change.

Rules that exist are taken as published as they stand.

Revision ID: wr_0003_rule_versions
Revises: wr_0002_automations
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wr_0003_rule_versions"
down_revision = "wr_0002_automations"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workflow"
_TABLE = "automation_rule_versions"


def upgrade() -> None:
    op.add_column(
        "automation_rules",
        # the default fills the rules that exist: no UPDATE under row security
        sa.Column("published_version", sa.Integer(), server_default="1"),
        schema=_SCHEMA,
    )
    op.alter_column(
        "automation_rules", "published_version", server_default=None, schema=_SCHEMA
    )
    op.add_column(
        "automation_rules",
        sa.Column("at_time", sa.String(5), nullable=False, server_default=""),
        schema=_SCHEMA,
    )
    op.add_column(
        "automation_runs",
        sa.Column("before_values", sa.JSON(), nullable=False, server_default="{}"),
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", sa.JSON(), nullable=False),
        sa.Column("saved_by", sa.Uuid(), nullable=False),
        sa.Column(
            "saved_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("published_by", sa.Uuid()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                f"{_SCHEMA}.automation_rules.tenant_id",
                f"{_SCHEMA}.automation_rules.id",
            ],
            ondelete="CASCADE",
            name="fk_automation_rule_versions_rule",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "rule_id", "version", name=f"uq_{_TABLE}_number"
        ),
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
    op.drop_column("automation_runs", "before_values", schema=_SCHEMA)
    op.drop_column("automation_rules", "at_time", schema=_SCHEMA)
    op.drop_column("automation_rules", "published_version", schema=_SCHEMA)
