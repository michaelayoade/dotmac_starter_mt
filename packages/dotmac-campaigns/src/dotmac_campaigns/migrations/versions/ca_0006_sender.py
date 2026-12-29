"""Who sends a campaign, so their rights can be asked again at sending.

Revision ID: ca_0006_sender
Revises: ca_0005_repeating
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0006_sender"
down_revision = "ca_0005_repeating"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def upgrade() -> None:
    op.add_column(
        "campaigns",
        sa.Column("sent_by_party_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("campaigns", "sent_by_party_id", schema=_SCHEMA)
