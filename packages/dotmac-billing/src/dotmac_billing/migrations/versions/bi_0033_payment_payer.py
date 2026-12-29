"""Who paid, where it was not the customer.

Revision ID: bi_0033_payment_payer
Revises: bi_0032_credit_ticket

Two nullable columns on the payments, written only when the payment is made.
Money paid back goes to whoever paid.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0033_payment_payer"
down_revision = "bi_0032_credit_ticket"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    for name, length in (("paid_by", 16), ("paid_by_name", 255)):
        op.add_column(
            "confirmed_settlements",
            sa.Column(name, sa.String(length), nullable=True),
            schema="mod_billing",
        )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    for name in ("paid_by_name", "paid_by"):
        op.drop_column("confirmed_settlements", name, schema="mod_billing")
