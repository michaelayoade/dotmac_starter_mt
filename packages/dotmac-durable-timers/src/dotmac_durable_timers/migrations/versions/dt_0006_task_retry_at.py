"""Count the times a run was asked to come back later. Additive; no new rights.

Revision ID: dt_0006_task_retry_at
Revises: dt_0005_tasks
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "dt_0006_task_retry_at"
down_revision = "dt_0005_tasks"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

_SCHEMA = "mod_timers"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.add_column(
        "task_runs",
        sa.Column("postponed", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.drop_column("task_runs", "postponed", schema=_SCHEMA)
