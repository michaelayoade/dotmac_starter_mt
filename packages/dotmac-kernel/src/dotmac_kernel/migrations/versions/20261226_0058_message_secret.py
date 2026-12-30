"""A message holding a one-time link or code says until when it works (D-313).

Its text is erased once it is finished (``delivery_dispatch.settle_dispatch``).

Revision ID: 0058_message_secret
Revises: 0057_page_drafts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0058_message_secret"
down_revision = "0057_page_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "communication_dispatches",
        sa.Column("secret_until", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("communication_dispatches", "secret_until")
