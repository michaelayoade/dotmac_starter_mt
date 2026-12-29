"""An issue line says which sold line it serves, from whatever stock.

Revision ID: iv_0014_used_for_a_sold_line
Revises: iv_0013_refused_draft
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0014_used_for_a_sold_line"
down_revision = "iv_0013_refused_draft"
branch_labels = None
depends_on = None

_TABLE = "stock_document_lines"
_SCHEMA = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("sold_line", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_index(
        "ix_stock_document_lines_sold_line",
        _TABLE,
        ["tenant_id", "sold_line"],
        schema=_SCHEMA,
        postgresql_where=sa.text("sold_line IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_stock_document_lines_sold_line", _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "sold_line", schema=_SCHEMA)
