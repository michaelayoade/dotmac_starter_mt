"""The day a customer account was closed.

Accounts closed before this have no day: none is made up.

Revision ID: cu_0006_closed_on
Revises: cu_0005_party_contacts_addresses
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0006_closed_on"
down_revision = "cu_0005_party_contacts_addresses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "customer_accounts",
        sa.Column("closed_on", sa.Date(), nullable=True),
        schema="mod_customers",
    )


def downgrade() -> None:
    op.drop_column("customer_accounts", "closed_on", schema="mod_customers")
