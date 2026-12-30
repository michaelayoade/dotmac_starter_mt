"""Watched devices, hourly readings and alarm rules.

Revision ID: no_0002_monitoring
Revises: no_0001_net_observability
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "no_0002_monitoring"
down_revision = "no_0001_net_observability"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netobs"
_TABLES = ("watched_devices", "measurement_hours", "alarm_rules")


def _head(short: str) -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_netobs_{short}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_netobs_{short}_tenant_id_id"),
    ]


def upgrade() -> None:
    op.create_table(
        "watched_devices",
        *_head("watched"),
        sa.Column("device_ref", sa.String(120), nullable=False),
        sa.Column("interfaces", sa.String(400), nullable=False),
        sa.Column("watched", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("reachable", sa.String(8)),
        sa.UniqueConstraint("tenant_id", "device_ref", name="uq_netobs_watched_device"),
        schema=_SCHEMA,
    )
    op.create_table(
        "measurement_hours",
        *_head("hours"),
        sa.Column("subject_ref", sa.String(200), nullable=False),
        sa.Column("metric_code", sa.String(120), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lowest", sa.Numeric(24, 6), nullable=False),
        sa.Column("highest", sa.Numeric(24, 6), nullable=False),
        sa.Column("average", sa.Numeric(24, 6), nullable=False),
        sa.Column("readings", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "subject_ref", "metric_code", "hour", name="uq_netobs_hour"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "alarm_rules",
        *_head("rules"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("metric_code", sa.String(120), nullable=False),
        sa.Column("compare", sa.String(8), nullable=False),
        sa.Column("threshold", sa.BigInteger(), nullable=False),
        sa.Column("for_readings", sa.Integer(), nullable=False),
        sa.Column("severity", sa.String(40), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_netobs_rule_name"),
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    for table in _TABLES:
        where = f"{_SCHEMA}.{table}"
        op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {where} "
            f"USING ({same}) WITH CHECK ({same})"
        )
        for role in ("app_user", "platform_api"):
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
