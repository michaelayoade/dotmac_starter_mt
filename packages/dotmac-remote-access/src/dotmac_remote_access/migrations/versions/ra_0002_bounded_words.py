"""The reason asked for and the reason ended get a length, so that they can be
shown beside their records.

Revision ID: ra_0002_bounded_words
Revises: ra_0001_remote_access
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ra_0002_bounded_words"
down_revision = "ra_0001_remote_access"
branch_labels = None
depends_on = None
_SCHEMA = "mod_remoteaccess"
_COLUMNS = (
    ("remote_access_requests", "purpose", False),
    ("remote_access_grants", "revocation_reason", True),
)


def upgrade() -> None:
    # refused by the database if a longer one is held: nothing is cut
    for table, column, optional in _COLUMNS:
        op.alter_column(
            table,
            column,
            type_=sa.String(2000),
            existing_type=sa.Text(),
            existing_nullable=optional,
            schema=_SCHEMA,
        )


def downgrade() -> None:
    for table, column, optional in _COLUMNS:
        op.alter_column(
            table,
            column,
            type_=sa.Text(),
            existing_type=sa.String(2000),
            existing_nullable=optional,
            schema=_SCHEMA,
        )
