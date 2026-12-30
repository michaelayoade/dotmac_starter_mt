"""What each merge changed, by id. One added column.

Revision ID: pt_0005_merge_moved_rows
Revises: pt_0004_identity_captures
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "pt_0005_merge_moved_rows"
down_revision = "pt_0004_identity_captures"
branch_labels = None
depends_on = None

_SCHEMA = "mod_party"


def upgrade() -> None:
    op.add_column(
        "party_merges",
        sa.Column(
            "moved_rows",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("party_merges", "moved_rows", schema=_SCHEMA)
