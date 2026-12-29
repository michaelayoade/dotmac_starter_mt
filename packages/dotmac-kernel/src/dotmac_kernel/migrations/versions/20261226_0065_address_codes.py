"""Wrong tries of a code sent to an address, on sign-in's ticket.

One column; no row changes.

Revision ID: 0065_address_codes
Revises: 0064_regions
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0065_address_codes"
down_revision = "0064_regions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "second_step_tickets",
        sa.Column("failed_attempts", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("second_step_tickets", "failed_attempts")
