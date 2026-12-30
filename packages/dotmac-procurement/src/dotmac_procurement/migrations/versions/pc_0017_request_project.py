"""A purchase request may name the project it is bought for, and keeps what
another application says of it apart from its own text.

Revision ID: pc_0017_request_project
Revises: pc_0018_order_old_number
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0017_request_project"
down_revision = "pc_0018_order_old_number"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"
_TABLE = "purchase_requisitions"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("project_id", sa.Uuid()), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("project_name", sa.String(200)), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("other_says", sa.Text()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "other_says", schema=_SCHEMA)
    op.drop_column(_TABLE, "project_name", schema=_SCHEMA)
    op.drop_column(_TABLE, "project_id", schema=_SCHEMA)
