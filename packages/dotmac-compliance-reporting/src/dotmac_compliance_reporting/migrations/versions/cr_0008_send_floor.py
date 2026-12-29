"""Sending by itself never catches up: the days it starts from, and why a file
waits."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0008_send_floor"
down_revision = "cr_0007_looked_files"
branch_labels = None
depends_on = None

_S = "mod_compliance"


def upgrade() -> None:
    for column in ("send_since", "file_job_since"):
        op.add_column("reporting_obligations", sa.Column(column, sa.Date()), schema=_S)
    op.add_column(
        "reporting_obligations",
        sa.Column("file_not_made", sa.String(300)),
        schema=_S,
    )
    op.add_column("sent_files", sa.Column("held_why", sa.String(300)), schema=_S)


def downgrade() -> None:
    op.drop_column("sent_files", "held_why", schema=_S)
    op.drop_column("reporting_obligations", "file_not_made", schema=_S)
    for column in ("file_job_since", "send_since"):
        op.drop_column("reporting_obligations", column, schema=_S)
