"""Restarts and factory resets a person asked for.

Revision ID: nc_0003_device_restarts
Revises: nc_0002_wanted_state
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0003_device_restarts"
down_revision = "nc_0002_wanted_state"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.create_table(
        "device_restarts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_restarts_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_restarts_id"),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{_SCHEMA}.device_access.tenant_id", f"{_SCHEMA}.device_access.id"],
            name="fk_netctrl_restarts_access",
            ondelete="RESTRICT",
        ),
        sa.Column("what", sa.String(16), nullable=False),
        sa.Column("why", sa.String(240), nullable=False),
        sa.Column("asked_by", sa.String(200), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("because", sa.String(120)),
        sa.Column("operation_ref", sa.String(80)),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_netctrl_one_open_restart",
        "device_restarts",
        ["tenant_id", "access_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("state IN ('asked', 'waiting')"),
    )
    where = f"{_SCHEMA}.device_restarts"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY device_restarts_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table("device_restarts", schema=_SCHEMA)
