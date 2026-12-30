"""Rules for the message page, and what each router was found ready for.

Revision ID: nc_0013_message_page
Revises: nc_0012_closing_place
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0013_message_page"
down_revision = "nc_0012_closing_place"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"
_TABLE = "message_page_rules"
_COLUMNS = (
    ("message_page_checked_at", sa.DateTime(timezone=True)),
    ("message_page_tried_at", sa.DateTime(timezone=True)),
    ("message_page_missing", sa.String(200)),
    ("message_page_said", sa.String(200)),
)


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netctrl_pagerule_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netctrl_pagerule_id"),
        sa.UniqueConstraint(
            "tenant_id", "scope", "target_ref", name="uq_netctrl_pagerule_target"
        ),
        sa.Column("scope", sa.String(8), nullable=False),
        sa.Column("target_ref", sa.String(200), nullable=False),
        sa.Column("allow", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("grounds", sa.String(120), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")
    for name, kind in _COLUMNS:
        op.add_column(
            "device_access", sa.Column(name, kind, nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for name, _ in _COLUMNS:
        op.drop_column("device_access", name, schema=_SCHEMA)
    op.drop_table(_TABLE, schema=_SCHEMA)
