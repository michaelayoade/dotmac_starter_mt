"""The task a run queues when it ends without success. Additive; no new rights.

Revision ID: dt_0009_task_failed_signal
Revises: dt_0008_platform_runs
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "dt_0009_task_failed_signal"
down_revision = "dt_0008_platform_runs"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

_SCHEMA = "mod_timers"
_TABLES = (
    (ModulePlane.TENANT, "task_runs"),
    (ModulePlane.PLATFORM, "platform_task_runs"),
)


def _selected() -> list[str]:
    planes = selected_module_planes(MODULE_CODE)
    return [table for plane, table in _TABLES if plane in planes]


def upgrade() -> None:
    for table in _selected():
        op.add_column(table, sa.Column("on_failed", sa.String(80)), schema=_SCHEMA)
        op.add_column(table, sa.Column("on_failed_lane", sa.String(40)), schema=_SCHEMA)


def downgrade() -> None:
    for table in _selected():
        op.drop_column(table, "on_failed_lane", schema=_SCHEMA)
        op.drop_column(table, "on_failed", schema=_SCHEMA)
