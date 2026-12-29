"""Which public page a mailing's link opens.

Revision ID: ca_0012_link_page
Revises: ca_0011_approved_words
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ca_0012_link_page"
down_revision = "ca_0011_approved_words"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("link_page", sa.String(60)), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("campaigns", "link_page", schema=_SCHEMA)
