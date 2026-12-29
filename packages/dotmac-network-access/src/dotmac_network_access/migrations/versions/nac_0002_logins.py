"""One login per service, and counters that hold more than 2 GB.

``nac_0001`` keeps its bytes. The counters were 32-bit, which a session of a
few gigabytes overflows. The downgrade refuses while a login or a larger
counter exists.

Revision ID: nac_0002_logins
Revises: nac_0001_network_access
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nac_0002_logins"
down_revision = "nac_0001_network_access"
branch_labels = None
depends_on = resolve_depends_on(("app_key_guard.v1",))

_SCHEMA = "mod_netaccess"
_COUNTERS = (
    ("accounting_observations", "input_octets"),
    ("accounting_observations", "output_octets"),
    ("accounting_observations", "session_seconds"),
    ("sessions", "input_octets"),
    ("sessions", "output_octets"),
)


def upgrade() -> None:
    for table, column in _COUNTERS:
        op.alter_column(table, column, type_=sa.BigInteger(), schema=_SCHEMA)
    at = sa.DateTime(timezone=True)
    op.create_table(
        "access_logins",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("pending_note", sa.String(255), nullable=True),
        sa.Column("service_ref", sa.String(160), nullable=False),
        sa.Column("username", sa.String(160), nullable=False),
        sa.Column("password_secret_sealed", sa.Text(), nullable=True),
        sa.Column("login_changed_at", at, nullable=True),
        sa.Column("old_form_secret_sealed", sa.Text(), nullable=True),
        sa.Column("old_form_changed_at", at, nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="login"),
        sa.Column("hardware_address", sa.String(64), nullable=True),
        sa.Column("state", sa.String(8), nullable=False, server_default="active"),
        sa.Column("fetched_ref", sa.String(240), nullable=True),
        sa.Column("retired_at", at, nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_netaccess_logins_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netaccess_logins_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "service_ref", name="uq_netaccess_login_service"
        ),
        sa.UniqueConstraint("tenant_id", "username", name="uq_netaccess_login_name"),
        sa.CheckConstraint(
            "state IN ('active', 'off')", name="ck_netaccess_login_state"
        ),
        sa.CheckConstraint(
            "kind IN ('login', 'automatic', 'fixed', 'hotspot')",
            name="ck_netaccess_login_kind",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_netaccess.access_logins ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_netaccess.access_logins FORCE ROW LEVEL SECURITY;
        CREATE POLICY access_logins_tenant_isolation
          ON mod_netaccess.access_logins
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_netaccess.access_logins TO app_user;
        """
    )


def downgrade() -> None:
    op.execute("LOCK TABLE mod_netaccess.access_logins IN ACCESS EXCLUSIVE MODE;")
    used = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM mod_netaccess.access_logins"))
        .scalar_one()
    )
    if used:
        raise RuntimeError(f"{used} login(s) would be lost")
    op.drop_table("access_logins", schema=_SCHEMA)
    for table, column in _COUNTERS:
        op.alter_column(table, column, type_=sa.Integer(), schema=_SCHEMA)
