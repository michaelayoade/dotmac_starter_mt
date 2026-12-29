"""Preset values for many customer devices.

Two new tables; going back drops them.

Revision ID: nc_0010_device_presets
Revises: nc_0009_firmware_profiles
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0010_device_presets"
down_revision = "nc_0009_firmware_profiles"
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


def _of(column: str, table: str, name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{table}.tenant_id", f"{_SCHEMA}.{table}.id"],
        name=name,
        ondelete="CASCADE",
    )


def upgrade() -> None:
    _table(
        "device_presets",
        "preset",
        sa.UniqueConstraint("tenant_id", "name", name="uq_netctrl_preset_name"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("connection", sa.String(160), nullable=False),
        sa.Column("match_path", sa.String(256)),
        sa.Column("match_value", sa.String(120)),
        sa.Column("parameters", sa.Text(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("asked_by", sa.String(200)),
        sa.Column("rollout_id", sa.Uuid()),
    )
    _table(
        "device_preset_devices",
        "presetdev",
        sa.UniqueConstraint(
            "tenant_id", "preset_id", "access_id", name="uq_netctrl_presetdev_once"
        ),
        _of("preset_id", "device_presets", "fk_netctrl_presetdev_preset"),
        _of("access_id", "device_access", "fk_netctrl_presetdev_access"),
        sa.Column("preset_id", sa.Uuid(), nullable=False),
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.Column("device_ref", sa.String(120), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("device_preset_devices", schema=_SCHEMA)
    op.drop_table("device_presets", schema=_SCHEMA)
