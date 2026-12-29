"""The approval a mailing waits for.

Revision ID: ca_0010_approval
Revises: ca_0009_connection
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0010_approval"
down_revision = "ca_0009_connection"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("approval_run_id", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("campaigns", "approval_run_id", schema=_SCHEMA)
