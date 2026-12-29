"""The stars of a review, on its conversation.

ADDS ONLY: one nullable column.

Revision ID: ib_0012_stars
Revises: ib_0011_facts
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "ib_0012_stars"
down_revision = "ib_0011_facts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.add_column(
        "conversations", sa.Column("stars", sa.Integer(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("conversations", "stars", schema=_SCHEMA)
