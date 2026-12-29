"""An administrator's schedule on a job's state row. Additive; no new rights.

Revision ID: dt_0007_job_schedule
Revises: dt_0006_task_retry_at
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "dt_0007_job_schedule"
down_revision = "dt_0006_task_retry_at"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

_SCHEMA = "mod_timers"
_CHECK = "ck_job_states_one_override"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.add_column(
        "job_states",
        sa.Column("override_interval_seconds", sa.Integer()),
        schema=_SCHEMA,
    )
    op.add_column(
        "job_states", sa.Column("override_cron", sa.String(120)), schema=_SCHEMA
    )
    op.create_check_constraint(
        _CHECK,
        "job_states",
        "override_interval_seconds IS NULL OR override_cron IS NULL",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.drop_constraint(_CHECK, "job_states", schema=_SCHEMA)
    op.drop_column("job_states", "override_cron", schema=_SCHEMA)
    op.drop_column("job_states", "override_interval_seconds", schema=_SCHEMA)
