"""The approval a post waits for.

Revision ID: ct_0003_approval
Revises: ct_0002_posts
"""

import sqlalchemy as sa

from alembic import op

revision = "ct_0003_approval"
down_revision = "ct_0002_posts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_content"


def upgrade() -> None:
    op.add_column(
        "content_items", sa.Column("approval_run_id", sa.Uuid()), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("content_items", "approval_run_id", schema=_SCHEMA)
