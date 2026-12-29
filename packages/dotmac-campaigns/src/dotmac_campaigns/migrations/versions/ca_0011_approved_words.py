"""Which published words of a message were approved.

Revision ID: ca_0011_approved_words
Revises: ca_0010_approval
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ca_0011_approved_words"
down_revision = "ca_0010_approval"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def upgrade() -> None:
    op.add_column(
        "campaign_steps",
        sa.Column("approved_words", sa.String(40)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("campaign_steps", "approved_words", schema=_SCHEMA)
