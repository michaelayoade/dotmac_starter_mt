"""The mark of an account closed because it never had anything.

Revision ID: cu_0019_closed_unused
Revises: cu_0020_asked_by
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0019_closed_unused"
down_revision = "cu_0020_asked_by"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "customer_accounts",
        sa.Column(
            "closed_unused", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema="mod_customers",
    )


def downgrade() -> None:
    op.drop_column("customer_accounts", "closed_unused", schema="mod_customers")
