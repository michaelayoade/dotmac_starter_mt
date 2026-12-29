"""wa_0002_session_digest: the column is a one-way digest and is named so.

Revision ID: wa_0002_session_digest
Revises: wa_0001_web_analytics
"""

from __future__ import annotations

from alembic import op

revision = "wa_0002_session_digest"
down_revision = "wa_0001_web_analytics"
branch_labels = None
depends_on = None

_SCHEMA = "mod_webanalytics"
_TABLES = ("session_projections", "session_event_links")


def upgrade() -> None:
    for table in _TABLES:
        op.alter_column(
            table, "session_key", new_column_name="session_digest", schema=_SCHEMA
        )


def downgrade() -> None:
    for table in _TABLES:
        op.alter_column(
            table, "session_digest", new_column_name="session_key", schema=_SCHEMA
        )
