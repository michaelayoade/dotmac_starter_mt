"""A day from which a record is retired; it stays.

Revision ID: fx_0005_rate_type_retired
Revises: fx_0004_books_source_kept
"""

import sqlalchemy as sa

from alembic import op

revision = "fx_0005_rate_type_retired"
down_revision = "fx_0004_books_source_kept"
branch_labels = None
depends_on = None

_SCHEMA = "mod_fx_policy"


def upgrade() -> None:
    op.add_column(
        "fx_rate_types",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("fx_rate_types", "retired_on", schema=_SCHEMA)
