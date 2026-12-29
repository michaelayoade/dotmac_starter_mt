"""Automation rules and their runs.

Revision ID: wr_0002_automations
Revises: wr_0001_runtime
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "wr_0002_automations"
down_revision = "wr_0001_runtime"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workflow"
_TABLES = ("automation_rules", "automation_runs")


def _common(name: str) -> tuple[Any, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
    )


def upgrade() -> None:
    op.create_table(
        "automation_rules",
        *_common("automation_rules"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("record_kind", sa.String(80), nullable=False),
        sa.Column("event", sa.String(20), nullable=False),
        sa.Column("event_value", sa.String(80), nullable=False),
        sa.Column("offset_days", sa.Integer(), nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("effect", sa.String(160), nullable=False),
        sa.Column("effect_values", sa.JSON(), nullable=False),
        sa.Column("maker_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("stop_others", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("paused_reason", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "event IN ('made', 'changed', 'status', 'date', 'schedule')",
            name="ck_automation_rules_event",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_automation_rules_tenant_kind",
        "automation_rules",
        ["tenant_id", "record_kind"],
        schema=_SCHEMA,
    )
    op.create_table(
        "automation_runs",
        *_common("automation_runs"),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("event_ref", sa.String(80), nullable=False),
        sa.Column("dedupe", sa.String(160), nullable=False),
        sa.Column("chain", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column(
            "made_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "tenant_id", "rule_id", "dedupe", name="uq_automation_runs_once"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                f"{_SCHEMA}.automation_rules.tenant_id",
                f"{_SCHEMA}.automation_rules.id",
            ],
            ondelete="CASCADE",
            name="fk_automation_runs_rule",
        ),
        sa.CheckConstraint(
            "status IN ('waiting', 'done', 'skipped', 'failed')",
            name="ck_automation_runs_status",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_automation_runs_waiting",
        "automation_runs",
        ["tenant_id", "status", "made_at"],
        schema=_SCHEMA,
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_user;"
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
