"""A message rule may name groups other modules offer.

Revision ID: ts_0008_rule_groups
Revises: ts_0007_screen_messages
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ts_0008_rule_groups"
down_revision = "ts_0007_screen_messages"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tstudio"


def upgrade() -> None:
    op.add_column(
        "notice_rules",
        sa.Column(
            "groups",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="[]",
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("notice_rules", "groups", schema=_SCHEMA)
