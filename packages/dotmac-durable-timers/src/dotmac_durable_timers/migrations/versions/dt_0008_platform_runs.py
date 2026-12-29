"""The platform plane's job runs and job states. Additive.

The platform peers of ``task_runs`` and ``job_states``, with no organisation
column and no row security: the privilege is the boundary (ADR-0023). NEW
RIGHTS: ``platform_api`` receives SELECT, INSERT, UPDATE and DELETE on these two
tables; ``app_user`` and both outbox dispatchers receive nothing. The wake-ups
are claimed from the platform outbox by ``platform_outbox_dispatcher`` through
the Kernel's typed claim, verified here. On either plane the family
``durable_timers.`` is kept for the runner's typed claims: a relay claiming
everything leaves it alone.

Revision ID: dt_0008_platform_runs
Revises: dt_0007_job_schedule
Create Date: 2026-12-23
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.claimed_families import (
    keep_event_family,
    release_event_family,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "dt_0008_platform_runs"
down_revision = "dt_0007_job_schedule"
branch_labels = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ("outbox_kept_families.v1",)
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES = (
    "platform_outbox_typed_claim.v1",
    "platform_audit_log.v1",
)

# Each edge once, and none to the audit log: the revision that supplies the typed
# claim comes after it, and Alembic fails on an edge to both. The audit log is
# still verified in ``upgrade``.
depends_on = tuple(
    dict.fromkeys(
        resolve_depends_on(
            COMMON_REQUIRES,
            module=MODULE_CODE,
            tenant=TENANT_REQUIRES,
            platform=PLATFORM_REQUIRES[:1],
        )
    )
)

_SCHEMA = "mod_timers"
_TABLES = ("platform_task_runs", "platform_job_states")
_TIMESTAMP = sa.DateTime(timezone=True)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    keep_event_family("durable_timers.")
    if ModulePlane.PLATFORM not in selected_module_planes(MODULE_CODE):
        return
    require_prerequisites(op.get_bind(), PLATFORM_REQUIRES)
    op.create_table(
        "platform_task_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False, server_default="task"),
        sa.Column("module_code", sa.String(120), nullable=False),
        sa.Column("task_code", sa.String(80), nullable=False),
        sa.Column("runner", sa.String(200)),
        sa.Column("lane", sa.String(40), nullable=False),
        sa.Column("args", postgresql.JSONB(), nullable=False),
        sa.Column("requested_by", sa.String(255)),
        sa.Column("correlation_id", sa.String(255)),
        sa.Column("schedule_id", sa.Uuid()),
        sa.Column("parent_run_id", sa.Uuid()),
        sa.Column("dedupe_key", sa.String(200)),
        sa.Column("concurrency_key", sa.String(200)),
        sa.Column("holds_key", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("queued_at", _TIMESTAMP, nullable=False),
        sa.Column("due_at", _TIMESTAMP, nullable=False),
        sa.Column("expires_at", _TIMESTAMP),
        sa.Column("started_at", _TIMESTAMP),
        sa.Column("finished_at", _TIMESTAMP),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crash_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step_no", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cursor", postgresql.JSONB()),
        sa.Column("progress_done", sa.Integer()),
        sa.Column("progress_total", sa.Integer()),
        sa.Column("run_token", sa.Uuid()),
        sa.Column("lease_until", _TIMESTAMP),
        sa.Column("wake_event_id", sa.Uuid()),
        sa.Column("result", postgresql.JSONB()),
        sa.Column("last_error_type", sa.String(120)),
        sa.Column("cancel_requested_at", _TIMESTAMP),
        sa.Column("refused_since", _TIMESTAMP),
        sa.Column(
            "effect_unknown", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column("checked_at", _TIMESTAMP),
        sa.Column("checked_by", sa.String(255)),
        sa.Column("settling", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("postponed", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint(
            "(checked_at IS NULL) = (checked_by IS NULL)",
            name="ck_platform_task_runs_checked",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'succeeded', 'failed', "
            "'cancelled', 'expired', 'refused')",
            name="ck_platform_task_runs_status",
        ),
        sa.CheckConstraint(
            "attempt >= 0 AND crash_count >= 0 AND step_no >= 0",
            name="ck_platform_task_runs_counts",
        ),
        sa.CheckConstraint(
            "kind IN ('task', 'job')", name="ck_platform_task_runs_kind"
        ),
        sa.CheckConstraint(
            "(status = 'running') = (run_token IS NOT NULL)",
            name="ck_platform_task_runs_token",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (lease_until IS NOT NULL)",
            name="ck_platform_task_runs_lease",
        ),
        schema=_SCHEMA,
    )
    for name, columns, where, unique in (
        (
            "uq_platform_task_runs_queued_dedupe",
            ["module_code", "task_code", "dedupe_key"],
            "dedupe_key IS NOT NULL AND status = 'queued'",
            True,
        ),
        (
            "uq_platform_task_runs_running_concurrency",
            ["concurrency_key"],
            "concurrency_key IS NOT NULL AND status = 'running'",
            True,
        ),
        ("ix_platform_task_runs_queued", ["queued_at"], None, False),
        (
            "ix_platform_task_runs_leased",
            ["lease_until"],
            "status = 'running'",
            False,
        ),
        (
            "ix_platform_task_runs_lane_due",
            ["lane", "due_at"],
            "status IN ('queued', 'waiting')",
            False,
        ),
        (
            "ix_platform_task_runs_key_waiting",
            ["concurrency_key", "due_at"],
            "concurrency_key IS NOT NULL AND status IN ('queued', 'waiting')",
            False,
        ),
        (
            "ix_platform_task_runs_finished",
            ["finished_at"],
            "finished_at IS NOT NULL",
            False,
        ),
        ("ix_platform_task_runs_settling", ["id"], "settling", False),
    ):
        op.create_index(
            name,
            "platform_task_runs",
            columns,
            unique=unique,
            schema=_SCHEMA,
            postgresql_where=None if where is None else sa.text(where),
        )
    op.create_table(
        "platform_job_states",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("module_code", sa.String(120), nullable=False),
        sa.Column("job_code", sa.String(120), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("paused_at", _TIMESTAMP),
        sa.Column("paused_by", sa.String(255)),
        sa.Column("override_interval_seconds", sa.Integer()),
        sa.Column("override_cron", sa.String(120)),
        sa.Column("last_run_at", _TIMESTAMP),
        sa.Column("last_generation", sa.Integer()),
        sa.Column("last_outcome", sa.String(20)),
        sa.Column("last_detail", sa.String(500)),
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("exhausted_event_id", sa.Uuid()),
        sa.Column("dead_letter_event_id", sa.Uuid()),
        sa.Column("dead_letter_generation", sa.Integer()),
        sa.Column("dead_lettered_at", _TIMESTAMP),
        sa.Column("updated_at", _TIMESTAMP, nullable=False),
        sa.UniqueConstraint(
            "module_code", "job_code", name="uq_platform_job_states_job"
        ),
        sa.CheckConstraint(
            "override_interval_seconds IS NULL OR override_cron IS NULL",
            name="ck_platform_job_states_one_override",
        ),
        schema=_SCHEMA,
    )
    for table in _TABLES:
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM app_user;")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} "
            "TO platform_api;"
        )


def downgrade() -> None:
    release_event_family("durable_timers.")
    if ModulePlane.PLATFORM not in selected_module_planes(MODULE_CODE):
        return
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {_SCHEMA}.{table} CASCADE;")
