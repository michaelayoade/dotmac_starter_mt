"""A part of a bank line may name the order it pays (D-575).

Revision ID: mf_0014_bank_part_order
Revises: mf_0012_arrangement_portal
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0014_bank_part_order"
down_revision = "mf_0012_arrangement_portal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_receipt_parts",
        sa.Column("order_number", sa.String(50), nullable=True),
        schema="mod_mflows",
    )


def downgrade() -> None:
    op.drop_column("bank_receipt_parts", "order_number", schema="mod_mflows")
