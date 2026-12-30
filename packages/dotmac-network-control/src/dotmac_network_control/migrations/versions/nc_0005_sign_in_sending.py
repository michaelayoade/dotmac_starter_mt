"""What may be sent to a sign-in server, and what was.

Revision ID: nc_0005_sign_in_sending
Revises: nc_0004_configurations
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0005_sign_in_sending"
down_revision = "nc_0004_configurations"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"
_MOMENT = sa.DateTime(timezone=True)


def _added() -> tuple[tuple[str, sa.Column], ...]:
    return (
        (
            "device_access",
            sa.Column(
                "send_chosen", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        ),
        ("device_access", sa.Column("adopted_at", _MOMENT)),
        ("device_sections", sa.Column("held_at", _MOMENT)),
        (
            "device_changes",
            sa.Column("harm", sa.String(16), nullable=False, server_default=""),
        ),
        ("device_changes", sa.Column("sent_at", _MOMENT)),
    )


def upgrade() -> None:
    for table, column in _added():
        op.add_column(table, column, schema=_SCHEMA)
    op.create_table(
        "send_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_send_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_send_id"),
        sa.Column("connection", sa.String(160), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "connection", name="uq_netctrl_send_connection"
        ),
        sa.Column("mode", sa.String(8), nullable=False, server_default="nothing"),
        sa.Column(
            "only_writer", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "unpaid_off", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("unpaid_since", _MOMENT),
        sa.Column("stopped_at", _MOMENT),
        sa.Column("stopped_why", sa.String(120)),
        sa.Column("waiting_back", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("waiting_since", _MOMENT),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.send_policies"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY send_policies_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table("send_policies", schema=_SCHEMA)
    for table, column in reversed(_added()):
        op.drop_column(table, column.name, schema=_SCHEMA)
