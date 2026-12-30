"""Whether customers report faults from the portal: on, as it was.

ADDS ONLY: `ticket_settings.portal_reports`.

Revision ID: tk_0024_portal_reports
Revises: tk_0023_complaint_classes
"""

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0024_portal_reports"
down_revision = "tk_0023_complaint_classes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.add_column(
        "ticket_settings",
        sa.Column(
            "portal_reports", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        schema="mod_tkt",
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.drop_column("ticket_settings", "portal_reports", schema="mod_tkt")
