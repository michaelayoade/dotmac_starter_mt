"""Whether the payer agreed to be named to the customer they pay for.

Revision ID: cu_0019_payer_named
Revises: cu_0017_name_change
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0019_payer_named"
down_revision = "cu_0017_name_change"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_pays_for"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "payer_named", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "payer_named", schema=_SCHEMA)
