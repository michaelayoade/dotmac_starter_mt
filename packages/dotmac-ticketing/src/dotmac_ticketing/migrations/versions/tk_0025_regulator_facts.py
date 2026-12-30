"""What a regulator's return asks of a ticket, and the company's choices for it
(all empty at start).

ADDS ONLY.

Revision ID: tk_0025_regulator_facts
Revises: tk_0024_portal_reports
"""

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0025_regulator_facts"
down_revision = "tk_0024_portal_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.add_column(
        "ticket_settings",
        sa.Column("return_levels", sa.String(500), nullable=False, server_default=""),
        schema="mod_tkt",
    )
    op.add_column(
        "ticket_settings",
        sa.Column(
            "return_reference_levels", sa.String(500), nullable=False, server_default=""
        ),
        schema="mod_tkt",
    )
    op.add_column(
        "ticket_settings",
        sa.Column(
            "return_languages", sa.String(500), nullable=False, server_default=""
        ),
        schema="mod_tkt",
    )
    op.add_column(
        "ticket_settings",
        sa.Column("return_devices", sa.String(500), nullable=False, server_default=""),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("return_level", sa.String(80), nullable=True),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("return_language", sa.String(80), nullable=True),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("return_device", sa.String(80), nullable=True),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("regulator_reference", sa.String(120), nullable=True),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("regulator_code", sa.String(60), nullable=True),
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("return_remark", sa.Text(), nullable=True),
        schema="mod_tkt",
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.drop_column("tickets", "return_level", schema="mod_tkt")
    op.drop_column("tickets", "return_language", schema="mod_tkt")
    op.drop_column("tickets", "return_device", schema="mod_tkt")
    op.drop_column("tickets", "regulator_reference", schema="mod_tkt")
    op.drop_column("tickets", "regulator_code", schema="mod_tkt")
    op.drop_column("tickets", "return_remark", schema="mod_tkt")
    op.drop_column("ticket_settings", "return_levels", schema="mod_tkt")
    op.drop_column("ticket_settings", "return_reference_levels", schema="mod_tkt")
    op.drop_column("ticket_settings", "return_languages", schema="mod_tkt")
    op.drop_column("ticket_settings", "return_devices", schema="mod_tkt")
