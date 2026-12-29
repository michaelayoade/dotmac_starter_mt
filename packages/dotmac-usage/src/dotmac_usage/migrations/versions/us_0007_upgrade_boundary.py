"""The first month charged after an upgrade is the next one, and a report keeps
when the login or the service last changed hands. It only adds: no kept row is
rewritten.

Revision ID: us_0007_upgrade_boundary
Revises: us_0006_confirmed_use
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "us_0007_upgrade_boundary"
down_revision = "us_0006_confirmed_use"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage"


def upgrade() -> None:
    op.add_column(
        "usage_feed_places", sa.Column("countable_from", sa.Date()), schema=_SCHEMA
    )
    op.add_column(
        "usage_session_reports",
        sa.Column("holder_changed_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("usage_session_reports", "holder_changed_at", schema=_SCHEMA)
    op.drop_column("usage_feed_places", "countable_from", schema=_SCHEMA)
