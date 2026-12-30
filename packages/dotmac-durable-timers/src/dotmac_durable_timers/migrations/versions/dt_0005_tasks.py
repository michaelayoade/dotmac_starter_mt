"""Task runs and task schedules (tenant plane only). Additive.

Both tables are under FORCE RLS in this revision. NEW RIGHTS: ``app_user``
receives SELECT, INSERT, UPDATE and DELETE on these two tables only. No right
for ``outbox_dispatcher`` and no new database function.

Revision ID: dt_0005_tasks
Revises: dt_0004_definer_pg_temp
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

from alembic import op

revision = "dt_0005_tasks"
down_revision = "dt_0004_definer_pg_temp"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

_SCHEMA = "mod_timers"
_TABLES = ("task_runs", "task_schedules")
_TIMESTAMP = sa.DateTime(timezone=True)


def _tenant_table_columns(table: str) -> list[SchemaItem]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
    ]


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.create_table(
        "task_runs",
        *_tenant_table_columns("task_runs"),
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
        sa.CheckConstraint(
            "(checked_at IS NULL) = (checked_by IS NULL)",
            name="ck_task_runs_checked",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_task_runs_tenant_id_id"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'succeeded', 'failed', "
            "'cancelled', 'expired', 'refused')",
            name="ck_task_runs_status",
        ),
        sa.CheckConstraint(
            "attempt >= 0 AND crash_count >= 0 AND step_no >= 0",
            name="ck_task_runs_counts",
        ),
        sa.CheckConstraint("kind IN ('task', 'job')", name="ck_task_runs_kind"),
        sa.CheckConstraint(
            "(status = 'running') = (run_token IS NOT NULL)",
            name="ck_task_runs_token",
        ),
        sa.CheckConstraint(
            "(status = 'running') = (lease_until IS NOT NULL)",
            name="ck_task_runs_lease",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_task_runs_queued_dedupe",
        "task_runs",
        ["tenant_id", "module_code", "task_code", "dedupe_key"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("dedupe_key IS NOT NULL AND status = 'queued'"),
    )
    op.create_index(
        "uq_task_runs_running_concurrency",
        "task_runs",
        ["tenant_id", "concurrency_key"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("concurrency_key IS NOT NULL AND status = 'running'"),
    )
    op.create_index(
        "ix_task_runs_tenant_queued",
        "task_runs",
        ["tenant_id", "queued_at"],
        schema=_SCHEMA,
    )
    for name, columns, where in (
        ("ix_task_runs_leased", ["tenant_id", "lease_until"], "status = 'running'"),
        (
            "ix_task_runs_lane_due",
            ["tenant_id", "lane", "due_at"],
            "status IN ('queued', 'waiting')",
        ),
        (
            "ix_task_runs_key_waiting",
            ["tenant_id", "concurrency_key", "due_at"],
            "concurrency_key IS NOT NULL AND status IN ('queued', 'waiting')",
        ),
        (
            "ix_task_runs_finished",
            ["tenant_id", "finished_at"],
            "finished_at IS NOT NULL",
        ),
        ("ix_task_runs_settling", ["tenant_id"], "settling"),
    ):
        op.create_index(
            name,
            "task_runs",
            columns,
            schema=_SCHEMA,
            postgresql_where=sa.text(where),
        )
    op.create_table(
        "task_schedules",
        *_tenant_table_columns("task_schedules"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("module_code", sa.String(120), nullable=False),
        sa.Column("task_code", sa.String(80), nullable=False),
        sa.Column("args", postgresql.JSONB(), nullable=False),
        sa.Column("interval_seconds", sa.Integer()),
        sa.Column("cron", sa.String(120)),
        sa.Column("timezone", sa.String(64)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "overrides",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("last_run_id", sa.Uuid()),
        sa.Column("next_due_at", _TIMESTAMP),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", _TIMESTAMP, nullable=False),
        sa.Column("updated_at", _TIMESTAMP, nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_task_schedules_tenant_name"),
        sa.CheckConstraint(
            "(interval_seconds IS NULL) <> (cron IS NULL)",
            name="ck_task_schedules_cadence",
        ),
        schema=_SCHEMA,
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table}
                USING (tenant_id = public.app_current_tenant_id())
                WITH CHECK (tenant_id = public.app_current_tenant_id());
            """
        )
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM platform_api;")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_user;"
        )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {_SCHEMA}.{table} CASCADE;")
