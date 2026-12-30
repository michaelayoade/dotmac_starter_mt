"""What a visitor sees of a lead source; empty: not shown to strangers.

Revision ID: sa_0029_public_source
Revises: sa_0028_heard_of_us
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0029_public_source"
down_revision = "sa_0028_heard_of_us"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "lead_sources", sa.Column("public_label", sa.String(80)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("lead_sources", "public_label", schema=_SCHEMA)
