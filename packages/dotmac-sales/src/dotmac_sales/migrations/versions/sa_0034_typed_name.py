"""A quote accepted by link keeps the name typed there.

Revision ID: sa_0034_typed_name
Revises: sa_0032_plan_choice
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0034_typed_name"
down_revision = "sa_0032_plan_choice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # the table's grants cover the new column (sa_0001)
    op.add_column(
        "quotes",
        sa.Column("accepted_typed_name", sa.String(200), nullable=True),
        schema="mod_sales",
    )


def downgrade() -> None:
    op.drop_column("quotes", "accepted_typed_name", schema="mod_sales")
