"""What the customer wrote, kept apart from the staff's description.

Revision ID: tk_0020_customer_text
Revises: tk_0019_about
"""

import sqlalchemy as sa

from alembic import op

revision = "tk_0020_customer_text"
down_revision = "tk_0019_about"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tkt"


def upgrade() -> None:
    op.add_column(
        "tickets", sa.Column("customer_text", sa.Text(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("tickets", "customer_text", schema=_SCHEMA)
