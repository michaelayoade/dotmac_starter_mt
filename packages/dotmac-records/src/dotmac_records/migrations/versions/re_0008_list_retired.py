"""A day from which a pick list is retired; it stays.

Revision ID: re_0008_list_retired
Revises: re_0007_company_needs
"""

import sqlalchemy as sa

from alembic import op

revision = "re_0008_list_retired"
down_revision = "re_0007_company_needs"
branch_labels = None
depends_on = None

_SCHEMA = "mod_records"


def upgrade() -> None:
    op.add_column(
        "pick_lists",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("pick_lists", "retired_on", schema=_SCHEMA)
