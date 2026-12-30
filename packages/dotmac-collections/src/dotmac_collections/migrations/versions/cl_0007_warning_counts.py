"""What a chasing case keeps so that only a warning that still counts leads to a
stop.

Revision ID: cl_0007_warning_counts
Revises: cl_0006_reminder_days

Three added columns, empty for cases already open: their warnings are given again.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cl_0007_warning_counts"
down_revision = "cl_0006_reminder_days"
branch_labels = None
depends_on = None

_SCHEMA = "mod_coll"
_TABLE = "chasing_cases"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    for name in ("free_since", "checked_at"):
        op.add_column(
            _TABLE, sa.Column(name, sa.DateTime(timezone=True)), schema=_SCHEMA
        )
    op.add_column(
        _TABLE,
        sa.Column("tries", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("collections"):
        return
    for name in ("tries", "checked_at", "free_since"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
