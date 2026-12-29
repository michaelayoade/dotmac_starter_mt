"""A withdrawn announcement stays (lr_0014).

One nullable column. Going back is refused while one is withdrawn: it would be
shown again.

Revision ID: lr_0014_announcement_withdrawn
Revises: lr_0013_session_attendance
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "lr_0014_announcement_withdrawn"
down_revision = "lr_0013_session_attendance"
branch_labels = None
depends_on = None

_SCHEMA = "mod_learning"
_WHERE = f"{_SCHEMA}.announcements"


def upgrade() -> None:
    op.add_column(
        "announcements",
        sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    # with the policy forced, the check would see no row at all
    op.execute(f"ALTER TABLE {_WHERE} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM {_WHERE} "  # noqa: S608
        "WHERE withdrawn_at IS NOT NULL) THEN "
        "RAISE EXCEPTION 'withdrawn announcements exist: not going back'; "
        "END IF; END $$"
    )
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.drop_column("announcements", "withdrawn_at", schema=_SCHEMA)
