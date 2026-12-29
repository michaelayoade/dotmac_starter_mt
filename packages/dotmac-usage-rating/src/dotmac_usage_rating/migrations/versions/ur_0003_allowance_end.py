"""An allowance can be ended from a month on.

Revision ID: ur_0003_allowance_end
Revises: ur_0002_allowances
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0003_allowance_end"
down_revision = "ur_0002_allowances"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage_rate"


def upgrade() -> None:
    op.add_column("usage_allowances", sa.Column("ends_from", sa.Date()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("usage_allowances", "ends_from", schema=_SCHEMA)
