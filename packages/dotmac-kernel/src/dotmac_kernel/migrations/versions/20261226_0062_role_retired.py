"""A role that is no longer used is retired, not deleted.

Adds one empty-able column; no row changes.

Revision ID: 0062_role_retired
Revises: 0061_link_sent
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0062_role_retired"
down_revision = "0061_link_sent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("roles", sa.Column("retired_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("roles", "retired_at")
