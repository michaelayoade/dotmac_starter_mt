"""Why the books refused a prepared issue, kept on the draft.

Revision ID: iv_0013_refused_draft
Revises: iv_0012_count_second_person
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0013_refused_draft"
down_revision = "iv_0012_count_second_person"
branch_labels = None
depends_on = None

_TABLE = "stock_documents"
_SCHEMA = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("refused_why", sa.String(500), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "refused_why", schema=_SCHEMA)
