"""Each move of a customer device's custody.

Revision ID: nc_0020_custody_events
Revises: nc_0019_call_ins
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0020_custody_events"
down_revision = "nc_0019_call_ins"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.create_table(
        "device_custody_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_custody_events_tenant",
            ondelete="CASCADE",
        ),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("device_ref", sa.String(120), nullable=False),
        sa.Column("was", sa.String(16), nullable=False),
        sa.Column("became", sa.String(16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("by_ref", sa.String(200), nullable=False),
        sa.Column("why", sa.String(240)),
        sa.Column("whose", sa.String(200)),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netctrl_custody_events_device",
        "device_custody_events",
        ["tenant_id", "access_id", "at"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.device_custody_events"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY device_custody_events_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table("device_custody_events", schema=_SCHEMA)
