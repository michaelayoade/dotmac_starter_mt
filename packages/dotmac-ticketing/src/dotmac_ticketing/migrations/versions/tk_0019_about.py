"""What a ticket is about: a service, a device, an invoice, a visit.

Revision ID: tk_0019_about
Revises: tk_0018_customer_and_status
"""

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0019_about"
down_revision = "tk_0018_customer_and_status"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tkt"
_COLUMNS = ("service_id", "device_id", "invoice_id", "visit_id")


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    for name in _COLUMNS:
        op.add_column(
            "tickets", sa.Column(name, sa.Uuid(), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    for name in reversed(_COLUMNS):
        op.drop_column("tickets", name, schema=_SCHEMA)
