"""A draft line says that another record made it, so no copy takes it along.

Revision ID: bi_0050_made_from_record
Revises: bi_0049_goodwill_holds
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0050_made_from_record"
down_revision = "bi_0049_goodwill_holds"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(
        "invoice_draft_lines",
        sa.Column(
            "made_from_record",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.drop_column("invoice_draft_lines", "made_from_record", schema=_SCHEMA)
