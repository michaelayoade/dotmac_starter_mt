"""The services a login was before, and until when; and which connection
reported each accounting report, so one of no session is told from an old one.

Moves made before this revision are not known and nothing is guessed for them.

Revision ID: nac_0005_login_moves
Revises: nac_0004_session_identity
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0005_login_moves"
down_revision = "nac_0004_session_identity"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netaccess"


def upgrade() -> None:
    op.add_column(
        "accounting_observations",
        sa.Column("connection_ref", sa.String(64)),
        schema=_SCHEMA,
    )
    for name, kind in (
        ("silent_since", sa.DateTime(timezone=True)),
        ("ended_by", sa.String(160)),
        ("ended_why", sa.String(255)),
    ):
        op.add_column("sessions", sa.Column(name, kind), schema=_SCHEMA)
    op.create_table(
        "access_login_moves",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("login_id", sa.Uuid(), nullable=False),
        sa.Column("former_service_ref", sa.String(160), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netaccess_login_moves_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netaccess_login_moves_login",
        "access_login_moves",
        ["tenant_id", "login_id", "until"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_netaccess.access_login_moves ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_netaccess.access_login_moves FORCE ROW LEVEL SECURITY;
        CREATE POLICY access_login_moves_tenant_isolation
          ON mod_netaccess.access_login_moves
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_netaccess.access_login_moves TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("access_login_moves", schema=_SCHEMA)
    for name in ("ended_why", "ended_by", "silent_since"):
        op.drop_column("sessions", name, schema=_SCHEMA)
    op.drop_column("accounting_observations", "connection_ref", schema=_SCHEMA)
