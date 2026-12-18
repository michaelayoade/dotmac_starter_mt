"""Store the exact rendered HTML part beside the rendered text of an intent.

Revision ID: ca_0004_delivery_html
Revises: ca_0003_recipient_stop
Create Date: 2026-12-18
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0004_delivery_html"
down_revision = "ca_0003_recipient_stop"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Expand only. Existing intents stay NULL, which means text-only. The
    # delivery gate returns the exact HTML later, and re-rendering could change
    # it. Table grants and forced RLS already cover the new column, and the
    # snapshot trigger is not attached to this table.
    op.add_column(
        "campaign_delivery_intents",
        sa.Column("rendered_html", sa.Text(), nullable=True),
        schema="mod_campaigns",
    )


def downgrade() -> None:
    raise NotImplementedError(
        "Removing rendered HTML would strand intents that already carry it; "
        "fix forward instead"
    )
