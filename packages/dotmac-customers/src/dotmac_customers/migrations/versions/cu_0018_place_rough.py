"""A point that is only a street or a town says so.

Revision ID: cu_0018_place_rough
Revises: cu_0016_place_changes
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0018_place_rough"
down_revision = "cu_0016_place_changes"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_place_changes"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("rough", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "rough", schema=_SCHEMA)
