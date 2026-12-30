"""An outbox row says when a load from a file queued it. Additive.

What is there already was not: false.

Revision ID: 0079_outbox_from_a_file
Revises: 0078_customer_portal_kept
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0079_outbox_from_a_file"
down_revision = "0078_customer_portal_kept"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_events",
        sa.Column("from_a_file", sa.Boolean, nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("outbox_events", "from_a_file")
