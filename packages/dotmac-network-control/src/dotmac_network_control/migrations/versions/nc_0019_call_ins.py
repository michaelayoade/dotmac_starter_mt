"""First calls of customer devices to the management server.

Revision ID: nc_0019_call_ins
Revises: nc_0018_login_moves
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0019_call_ins"
down_revision = "nc_0018_login_moves"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.create_table(
        "acs_call_ins",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_acs_call_ins_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_acs_call_ins_id"),
        sa.Column("connection", sa.String(160), nullable=False),
        sa.Column("remote_ref", sa.String(256), nullable=False),
        sa.Column("serial_number", sa.String(128), nullable=False),
        sa.Column("maker", sa.String(128)),
        sa.Column("device_model", sa.String(128)),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "connection", "remote_ref", name="uq_netctrl_call_in"
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.acs_call_ins"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY acs_call_ins_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table("acs_call_ins", schema=_SCHEMA)
