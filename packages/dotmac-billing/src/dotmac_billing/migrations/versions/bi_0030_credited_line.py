"""Which line of an invoice a line of a credit note takes off.

Revision ID: bi_0030_credited_line
Revises: bi_0029_another_payment

One nullable column on the lines, written only when the line is inserted.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0030_credited_line"
down_revision = "bi_0029_another_payment"
branch_labels = None
depends_on = None


def _tables() -> tuple[str, ...]:
    """Those of the planes this installation has; the others were never made."""
    planes = selected_module_planes("billing")
    tables: tuple[str, ...] = ()
    if ModulePlane.TENANT in planes:
        tables += ("document_lines",)
    if ModulePlane.PLATFORM in planes:
        tables += ("platform_document_lines",)
    return tables


def upgrade() -> None:
    for table in _tables():
        op.add_column(
            table,
            sa.Column("credits_line_id", sa.Uuid(), nullable=True),
            schema="mod_billing",
        )


def downgrade() -> None:
    for table in _tables():
        op.drop_column(table, "credits_line_id", schema="mod_billing")
