"""One open session for one number of one access server, so a number used
again, after a restart or by a second server, is its own session.

Rows from before keep their server as it stands and no connection: nothing is
guessed. The downgrade refuses once two sessions share a number.

Revision ID: nac_0004_session_identity
Revises: nac_0003_off_cause
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0004_session_identity"
down_revision = "nac_0003_off_cause"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netaccess"


def upgrade() -> None:
    op.add_column(
        "sessions", sa.Column("connection_ref", sa.String(64)), schema=_SCHEMA
    )
    op.add_column(
        "accounting_observations",
        sa.Column("session_id", sa.Uuid()),
        schema=_SCHEMA,
    )
    op.drop_constraint("uq_netaccess_session_ref", "sessions", schema=_SCHEMA)
    op.add_column("sessions", sa.Column("unique_ref", sa.String(128)), schema=_SCHEMA)
    op.create_index(
        "uq_netaccess_open_session",
        "sessions",
        [
            "tenant_id",
            sa.text("coalesce(connection_ref, '')"),
            "nas_ref",
            "session_ref",
        ],
        unique=True,
        postgresql_where=sa.text("state = 'active'"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netaccess_sessions_number",
        "sessions",
        ["tenant_id", "nas_ref", "session_ref"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.create_unique_constraint(
        "uq_netaccess_session_ref",
        "sessions",
        ["tenant_id", "session_ref"],
        schema=_SCHEMA,
    )
    op.drop_index("ix_netaccess_sessions_number", "sessions", schema=_SCHEMA)
    op.drop_index("uq_netaccess_open_session", "sessions", schema=_SCHEMA)
    op.drop_column("sessions", "unique_ref", schema=_SCHEMA)
    op.drop_column("accounting_observations", "session_id", schema=_SCHEMA)
    op.drop_column("sessions", "connection_ref", schema=_SCHEMA)
