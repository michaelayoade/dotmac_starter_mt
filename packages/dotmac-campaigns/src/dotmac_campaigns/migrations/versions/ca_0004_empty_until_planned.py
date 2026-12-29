"""Time, sender, window and template may wait until "Plan"; a failed status.

Revision ID: ca_0004_empty_until_planned
Revises: ca_0003_recipient_stop
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0004_empty_until_planned"
down_revision = "ca_0003_recipient_stop"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"
_LATER = (
    ("campaigns", "scheduled_at"),
    ("campaign_revisions", "timezone"),
    ("campaign_revisions", "send_window_start"),
    ("campaign_revisions", "send_window_end"),
    ("campaign_revisions", "sender_key"),
    ("campaign_steps", "template_slug"),
)


def upgrade() -> None:
    for table, column in _LATER:
        op.alter_column(table, column, nullable=True, schema=_SCHEMA)
    op.add_column(
        "campaigns",
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "campaigns",
        sa.Column("failure_reason", sa.String(255), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("campaigns", "failure_reason", schema=_SCHEMA)
    op.drop_column("campaigns", "failed_at", schema=_SCHEMA)
    # fails, and should, while a draft still has an empty value
    for table, column in _LATER:
        op.alter_column(table, column, nullable=False, schema=_SCHEMA)
