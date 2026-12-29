"""A grant says why nothing can be sent to shut it.

Revision ID: ra_0004_why_not_shut
Revises: ra_0003_confirmed_states
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ra_0004_why_not_shut"
down_revision = "ra_0003_confirmed_states"
branch_labels = None
depends_on = None
_SCHEMA = "mod_remoteaccess"
_TABLE = "remote_access_grants"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("closing_blocked", sa.String(200), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "closing_blocked", schema=_SCHEMA)
