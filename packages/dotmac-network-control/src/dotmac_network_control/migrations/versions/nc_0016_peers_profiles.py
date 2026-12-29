"""WireGuard peers and sign-in profiles.

Two new tables; going back drops them.

Revision ID: nc_0016_peers_profiles
Revises: nc_0015_moved_from
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0016_peers_profiles"
down_revision = "nc_0015_moved_from"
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
        "wireguard_peers",
        "wgpeer",
        sa.Column("access_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            [f"{_SCHEMA}.device_access.tenant_id", f"{_SCHEMA}.device_access.id"],
            name="fk_netctrl_wgpeer_access",
        ),
        sa.UniqueConstraint(
            "tenant_id", "access_id", "name", name="uq_netctrl_wgpeer_once"
        ),
        sa.Column("interface", sa.String(64), nullable=False),
        sa.Column("public_key", sa.String(64), nullable=False),
        sa.Column("allowed_address", sa.String(300), nullable=False),
        sa.Column("endpoint_address", sa.String(200)),
        sa.Column("endpoint_port", sa.Integer()),
        sa.Column("keepalive_seconds", sa.Integer()),
        sa.Column("preshared_key_secret_sealed", sa.Text()),
        sa.Column("key_changed_at", sa.DateTime(timezone=True)),
        sa.Column("state", sa.String(8), nullable=False, server_default="draft"),
    )
    _table(
        "sign_in_profiles",
        "signprofile",
        sa.UniqueConstraint("tenant_id", "name", name="uq_netctrl_signprofile_name"),
        sa.UniqueConstraint(
            "tenant_id", "service_kind", name="uq_netctrl_signprofile_kind"
        ),
        sa.Column("service_kind", sa.String(64), nullable=False),
        sa.Column("idle_timeout_seconds", sa.Integer()),
        sa.Column("simultaneous_use", sa.Integer()),
        sa.Column("server_group", sa.String(64)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_table("sign_in_profiles", schema=_SCHEMA)
    op.drop_table("wireguard_peers", schema=_SCHEMA)
