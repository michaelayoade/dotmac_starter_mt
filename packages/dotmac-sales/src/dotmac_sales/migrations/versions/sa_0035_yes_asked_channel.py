"""Which channels a number was asked to confirm a yes about.

Revision ID: sa_0035_yes_asked_channel
Revises: sa_0034_typed_name
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0035_yes_asked_channel"
down_revision = "sa_0034_typed_name"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = "lead_enquiries"
_COLUMN = "yes_asked_channel"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(40)), schema=_SCHEMA)
    # an enquiry gives the app UPDATE column by column
    op.execute(f"GRANT UPDATE ({_COLUMN}) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_column(_TABLE, _COLUMN, schema=_SCHEMA)
