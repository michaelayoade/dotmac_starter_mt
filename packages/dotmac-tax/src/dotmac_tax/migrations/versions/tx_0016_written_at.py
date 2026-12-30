"""When a register entry was written, by the database's clock (D-960).

Revision ID: tx_0016_written_at
Revises: tx_0015_vat_by_total

One new column. Rows there are stay empty and go by ``determined_at``.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0016_written_at"
down_revision = "tx_0015_vat_by_total"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_TABLE = "tax_determination_sets"


def upgrade() -> None:
    # added without a default, so no existing row is rewritten as written today
    op.add_column(
        _TABLE,
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.alter_column(_TABLE, "written_at", server_default=sa.func.now(), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "written_at", schema=_SCHEMA)
