"""Firmware images and named sets of OLT profiles.

Two new tables; going back drops them.

Revision ID: nc_0009_firmware_profiles
Revises: nc_0008_home_devices
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0009_firmware_profiles"
down_revision = "nc_0008_home_devices"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netctrl"


def _table(name: str, short: str, *columns: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_netctrl_{short}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_netctrl_{short}_id"),
        sa.UniqueConstraint("tenant_id", "name", name=f"uq_netctrl_{short}_name"),
        sa.Column("name", sa.String(120), nullable=False),
        *columns,
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def upgrade() -> None:
    _table(
        "device_firmware",
        "firmware",
        sa.Column("file_name", sa.String(160), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("version", sa.String(80), nullable=False),
        sa.Column("version_path", sa.String(256), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    _table(
        "olt_profiles",
        "oltprofile",
        sa.Column("line_profile", sa.Integer(), nullable=False),
        sa.Column("service_profile", sa.Integer(), nullable=False),
        sa.Column("vlan", sa.Integer(), nullable=False),
        sa.Column("user_vlan", sa.Integer(), nullable=False),
        sa.Column("traffic_profile", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("olt_profiles", schema=_SCHEMA)
    op.drop_table("device_firmware", schema=_SCHEMA)
