"""Which sign-in connection counts each access server, and what the session
rules keep. It only adds: no kept row is rewritten.

Revision ID: nac_0009_one_counting_connection
Revises: nac_0008_reports_of_no_session
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0009_one_counting_connection"
down_revision = "nac_0008_reports_of_no_session"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netaccess"
_MOMENT = sa.DateTime(timezone=True)
_ADDED = (
    ("sessions", "also_started_at", _MOMENT),
    ("sessions", "seconds", sa.BigInteger()),
    ("sessions", "rose_at", _MOMENT),
    ("sessions", "first_seen_at", _MOMENT),
    ("sessions", "use_state", sa.String(16)),
    ("accounting_observations", "row_started_at", _MOMENT),
    ("accounting_observations", "kept_at", _MOMENT),
)


def upgrade() -> None:
    for table, name, kind in _ADDED:
        op.add_column(table, sa.Column(name, kind), schema=_SCHEMA)
    op.create_index(
        "ix_netaccess_accounting_of_session",
        "accounting_observations",
        ["tenant_id", "session_id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netaccess_accounting_kept",
        "accounting_observations",
        ["tenant_id", "kept_at", "id"],
        postgresql_where=sa.text("kept_at IS NOT NULL"),
        sqlite_where=sa.text("kept_at IS NOT NULL"),
        schema=_SCHEMA,
    )
    op.create_table(
        "counting_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("nas_ref", sa.String(200), nullable=False),
        sa.Column("connection_ref", sa.String(64), nullable=False),
        sa.Column("from_at", _MOMENT, nullable=False),
        sa.Column("counts_from", _MOMENT),
        sa.Column("until_at", _MOMENT),
        sa.Column("chosen_by", sa.String(160), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_netaccess_counting_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_netaccess_counting_current",
        "counting_connections",
        ["tenant_id", "nas_ref"],
        unique=True,
        postgresql_where=sa.text("until_at IS NULL"),
        sqlite_where=sa.text("until_at IS NULL"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_netaccess.counting_connections ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_netaccess.counting_connections FORCE ROW LEVEL SECURITY;
        CREATE POLICY counting_connections_tenant_isolation
          ON mod_netaccess.counting_connections
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_netaccess.counting_connections TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("counting_connections", schema=_SCHEMA)
    for name in ("ix_netaccess_accounting_kept", "ix_netaccess_accounting_of_session"):
        op.drop_index(name, "accounting_observations", schema=_SCHEMA)
    for table, name, _ in reversed(_ADDED):
        op.drop_column(table, name, schema=_SCHEMA)
