"""oe_0003_record_removal: escalations about a record go when it is removed.

Revision ID: oe_0003_record_removal
Revises: oe_0002_event_surface
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    declare_subject_rows,
    withdraw_subject_rows,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "oe_0003_record_removal"
down_revision = "oe_0002_event_surface"
branch_labels = None

_SCHEMA = "mod_escalations"
REQUIRES = ("record_removal.v1",)

depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for step, table in enumerate(
        ("escalation_rooms", "escalation_participants", "escalation_instances"), 1
    ):
        declare_subject_rows(
            table, schema=_SCHEMA, column="subject_reference", step=step
        )


def downgrade() -> None:
    withdraw_subject_rows(schema=_SCHEMA)
