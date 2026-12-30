"""A purchase order line may name its own project.

Revision ID: pc_0013_line_project
Revises: pc_0012_supplier_contracts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0013_line_project"
down_revision = "pc_0012_supplier_contracts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"
_TABLE = "purchase_order_lines"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("project_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE,
        sa.Column("project_name", sa.String(200), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "project_name", schema=_SCHEMA)
    op.drop_column(_TABLE, "project_id", schema=_SCHEMA)
