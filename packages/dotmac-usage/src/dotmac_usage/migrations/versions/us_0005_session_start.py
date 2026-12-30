"""A report keeps when its session started. The first report of a session seen
long after that counts nothing and says from which day it wasn't read.

Revision ID: us_0005_session_start
Revises: us_0004_holder_of_the_moment
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "us_0005_session_start"
down_revision = "us_0004_holder_of_the_moment"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage"
_TABLE = "usage_session_reports"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("started_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column(_TABLE, sa.Column("unread_since", sa.Date()), schema=_SCHEMA)
    op.add_column(
        _TABLE,
        sa.Column("carried", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    # Reports already counted keep their first counter counted: without a start
    # it would be taken off at the session's next report.
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"UPDATE {_SCHEMA}.{_TABLE} "  # noqa: S608
        "SET started_at = reported_at, carried = true;"
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.drop_column(_TABLE, "unread_since", schema=_SCHEMA)
    op.drop_column(_TABLE, "carried", schema=_SCHEMA)
    op.drop_column(_TABLE, "started_at", schema=_SCHEMA)
