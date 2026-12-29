"""As whom a run was asked for. Additive; no new rights.

Revision ID: dt_0010_requester_audience
Revises: dt_0009_task_failed_signal
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "dt_0010_requester_audience"
down_revision = "dt_0009_task_failed_signal"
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
            sa.Column("requested_audience", sa.String(40)),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        op.drop_column("task_runs", "requested_audience", schema=_SCHEMA)
