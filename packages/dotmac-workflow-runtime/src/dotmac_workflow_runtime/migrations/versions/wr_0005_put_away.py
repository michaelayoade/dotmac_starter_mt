"""A rule can be put away; a failed run tried again says who asked.

Revision ID: wr_0005_put_away
Revises: wr_0004_ready_sets
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wr_0005_put_away"
down_revision = "wr_0004_ready_sets"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workflow"


def upgrade() -> None:
    op.add_column(
        "automation_rules",
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column(
        "automation_rules", sa.Column("archived_by", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column("automation_runs", sa.Column("asked_by", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("automation_runs", "asked_by", schema=_SCHEMA)
    op.drop_column("automation_rules", "archived_by", schema=_SCHEMA)
    op.drop_column("automation_rules", "archived_at", schema=_SCHEMA)
