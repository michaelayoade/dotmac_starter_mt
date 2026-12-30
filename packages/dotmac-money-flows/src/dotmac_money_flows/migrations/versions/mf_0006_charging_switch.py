"""The switch that says whether the company charges by itself.

Revision ID: mf_0006_charging_switch
Revises: mf_0005_money_waiting
Create Date: 2026-12-27

One new table. No row is made: charging is off.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0006_charging_switch"
down_revision = "mf_0005_money_waiting"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    op.create_table(
        "charging_switches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("why", sa.String(255), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("status", sa.String(5), nullable=False, server_default="draft"),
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
        sa.CheckConstraint(
            "status IN ('draft', 'on', 'off')", name="ck_charging_switches_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_charging_switches_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_charging_switches_on",
        "charging_switches",
        ["tenant_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'on'"),
    )
    op.execute(
        """
        ALTER TABLE mod_mflows.charging_switches ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_mflows.charging_switches FORCE ROW LEVEL SECURITY;
        CREATE POLICY charging_switches_tenant_isolation ON mod_mflows.charging_switches
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_mflows.charging_switches TO app_user;
        """
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.charging_switches)")  # noqa: S608
    ):
        raise RuntimeError("cannot downgrade mf_0006: its records exist")
    op.drop_table("charging_switches", schema=_SCHEMA)
