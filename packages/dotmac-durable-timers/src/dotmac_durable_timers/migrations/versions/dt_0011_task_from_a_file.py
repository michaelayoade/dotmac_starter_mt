"""A task run says when a load from a file queued it. Additive; no new rights.

Revision ID: dt_0011_task_from_a_file
Revises: dt_0010_requester_audience
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "dt_0011_task_from_a_file"
down_revision = "dt_0010_requester_audience"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

_SCHEMA = "mod_timers"


def upgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        op.add_column(
            "task_runs",
            sa.Column(
                "from_a_file", sa.Boolean, nullable=False, server_default=sa.false()
            ),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        op.drop_column("task_runs", "from_a_file", schema=_SCHEMA)
