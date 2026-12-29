"""Who asked for a change of name, so that the answer reaches them too.

Revision ID: cu_0020_asked_by
Revises: cu_0018_place_rough
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0020_asked_by"
down_revision = "cu_0018_place_rough"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_name_changes"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("asked_by", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "asked_by", schema=_SCHEMA)
