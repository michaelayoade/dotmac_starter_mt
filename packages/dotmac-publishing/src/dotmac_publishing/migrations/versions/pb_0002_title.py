"""A publication says what it is: the title of its own copy of the words.

Revision ID: pb_0002_title
Revises: pb_0001_publishing
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pb_0002_title"
down_revision = "pb_0001_publishing"
branch_labels = None

_SCHEMA = "mod_publishing"


def upgrade() -> None:
    op.add_column(
        "publication_releases",
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("publication_releases", "title", schema=_SCHEMA)
