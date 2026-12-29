"""A return to a supplier can be approved before it is sent.

Revision ID: pc_0010_return_approval
Revises: pc_0009_material_releases
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0010_return_approval"
down_revision = "pc_0009_material_releases"
branch_labels = None
depends_on = None

_TABLE = "supplier_returns"
_SCHEMA = "mod_procurement"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("approved_on", sa.Date(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE,
        sa.Column("approved_digest", sa.String(64), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "approved_digest", schema=_SCHEMA)
    op.drop_column(_TABLE, "approved_on", schema=_SCHEMA)
