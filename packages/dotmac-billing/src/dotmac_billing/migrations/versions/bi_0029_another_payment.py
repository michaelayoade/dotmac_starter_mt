"""Why a receipt that looked like one already in is another payment.

Revision ID: bi_0029_another_payment
Revises: bi_0028_payment_days

One nullable column, written only when the receipt is inserted (the table stays
append-only).
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0029_another_payment"
down_revision = "bi_0028_payment_days"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(
        "confirmed_settlements",
        sa.Column("another_payment", sa.Text(), nullable=True),
        schema="mod_billing",
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.drop_column("confirmed_settlements", "another_payment", schema="mod_billing")
