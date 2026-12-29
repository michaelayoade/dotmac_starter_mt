"""pf_0001_lists_and_goals: the settings lists, goals and their measured values.
A measured value can't be changed or removed by the program's login; only its
approval is written afterwards.

Revision ID: pf_0001_lists_and_goals
Revises: (lineage root)
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op
from dotmac_performance.migrations import ddl

revision = "pf_0001_lists_and_goals"
down_revision = None
branch_labels = ("performance",)

REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
    "staff_directory_catalog.v1",
    "staff_department_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_VIEWS = ("money", "customer", "work", "learning")
_GOAL = (
    "draft",
    "active",
    "on_track",
    "at_risk",
    "achieved",
    "completed",
    "missed",
    "moved",
    "cancelled",
)

_SCHEMA = "mod_perf"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute("CREATE SCHEMA IF NOT EXISTS mod_perf")
    op.execute("GRANT USAGE ON SCHEMA mod_perf TO app_user, platform_api")
    ddl.table(
        "result_areas",
        ddl.column("code", sa.String(40)),
        ddl.column("name", sa.String(160)),
        ddl.column("description", sa.Text(), null=True),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("job_title_id", sa.Uuid(), null=True),
        ddl.percent("weight", null=True),
        ddl.column("category", sa.String(80), null=True),
        ddl.column("how_measured", sa.String(500), null=True),
        ddl.flag("active", True),
        ddl.check("result_areas", "weight", "weight >= 0 AND weight <= 100"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_result_areas_code"),
        keys=(
            ("department_id", ddl.DEPARTMENTS),
            ("job_title_id", ddl.JOB_TITLES),
        ),
    )
    ddl.table(
        "goal_templates",
        ddl.column("name", sa.String(160)),
        ddl.column("result_area_id", sa.Uuid(), null=True),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("job_title_id", sa.Uuid(), null=True),
        ddl.column("sort", sa.String(80), null=True),
        ddl.column("counted", sa.String(7)),
        ddl.column("often", sa.String(9)),
        ddl.amount("target"),
        ddl.column("unit", sa.String(40), null=True),
        ddl.percent("weight", null=True),
        ddl.column("view", sa.String(8)),
        ddl.flag("lower_is_better", False),
        ddl.percent("green_at", null=True),
        ddl.percent("amber_at", null=True),
        ddl.column("from_day", sa.Date(), null=True),
        ddl.column("until_day", sa.Date(), null=True),
        ddl.flag("active", True),
        ddl.one_of(
            "goal_templates", "counted", "amount", "number", "percent", "yes_no"
        ),
        ddl.one_of(
            "goal_templates",
            "often",
            "once",
            "weekly",
            "monthly",
            "quarterly",
            "yearly",
        ),
        ddl.one_of("goal_templates", "view", *_VIEWS),
        ddl.check("goal_templates", "weight", "weight >= 0 AND weight <= 100"),
        ddl.check("goal_templates", "green_at", "green_at >= 0"),
        ddl.check("goal_templates", "amber_at", "amber_at >= 0"),
        ddl.check(
            "goal_templates",
            "period",
            "until_day IS NULL OR from_day IS NULL OR until_day >= from_day",
        ),
        keys=(
            ("result_area_id", "result_areas"),
            ("department_id", ddl.DEPARTMENTS),
            ("job_title_id", ddl.JOB_TITLES),
        ),
    )
    ddl.table(
        "appraisal_templates",
        ddl.column("code", sa.String(40)),
        ddl.column("name", sa.String(160)),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("job_title_id", sa.Uuid(), null=True),
        ddl.column("highest_score", sa.Integer(), null=True),
        ddl.column("status", sa.String(6)),
        ddl.check("appraisal_templates", "highest_score", "highest_score >= 1"),
        ddl.one_of("appraisal_templates", "status", "draft", "active"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_appraisal_templates_code"),
        keys=(
            ("department_id", ddl.DEPARTMENTS),
            ("job_title_id", ddl.JOB_TITLES),
        ),
    )
    ddl.table(
        "template_areas",
        ddl.column("template_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("result_area_id", sa.Uuid()),
        ddl.percent("weight"),
        ddl.check("template_areas", "weight", "weight >= 0 AND weight <= 100"),
        sa.UniqueConstraint(
            "tenant_id", "template_id", "line", name="uq_template_areas_line"
        ),
        keys=(
            ("template_id", "appraisal_templates"),
            ("result_area_id", "result_areas"),
        ),
    )
    ddl.table(
        "goals",
        ddl.column("employee_id", sa.Uuid()),
        ddl.column("name", sa.String(200)),
        ddl.column("description", sa.Text(), null=True),
        ddl.column("result_area_id", sa.Uuid(), null=True),
        ddl.column("from_day", sa.Date()),
        ddl.column("until_day", sa.Date()),
        ddl.amount("target"),
        ddl.amount("lowest", null=True),
        ddl.amount("best", null=True),
        ddl.column("unit", sa.String(40), null=True),
        ddl.flag("lower_is_better", False),
        ddl.percent("weight", null=True),
        ddl.percent("green_at", null=True),
        ddl.percent("amber_at", null=True),
        ddl.column("notes", sa.Text(), null=True),
        ddl.column("measure_code", sa.String(120), null=True),
        ddl.flag("proposed_by_self", False),
        ddl.amount("achieved", null=True),
        ddl.percent("score", null=True),
        ddl.column("status", sa.String(9)),
        ddl.check("goals", "weight", "weight >= 0 AND weight <= 100"),
        ddl.check("goals", "green_at", "green_at >= 0"),
        ddl.check("goals", "amber_at", "amber_at >= 0"),
        ddl.check("goals", "score", "score >= 0"),
        ddl.check("goals", "period", "until_day >= from_day"),
        ddl.one_of("goals", "status", *_GOAL),
        keys=(
            ("employee_id", ddl.EMPLOYEES),
            ("result_area_id", "result_areas"),
        ),
    )
    op.create_index(
        "ix_goals_employee",
        "goals",
        ["tenant_id", "employee_id", "until_day"],
        schema=_SCHEMA,
    )
    ddl.table(
        "goal_measures",
        ddl.column("goal_id", sa.Uuid()),
        ddl.column("value_date", sa.Date()),
        ddl.amount("value"),
        ddl.percent("score"),
        ddl.column("proof", sa.String(500), null=True),
        ddl.column("how", sa.String(8)),
        ddl.column("by_id", sa.Uuid(), null=True),
        ddl.column("approved_by_id", sa.Uuid(), null=True),
        ddl.column("approved_on", sa.Date(), null=True),
        ddl.one_of("goal_measures", "how", "by_hand", "system"),
        keys=(
            ("goal_id", "goals"),
            ("by_id", ddl.PARTIES),
            ("approved_by_id", ddl.PARTIES),
        ),
        writes="SELECT, INSERT",
    )
    op.execute(
        "GRANT UPDATE (approved_by_id, approved_on, updated_at) "
        "ON mod_perf.goal_measures TO app_user"
    )


def downgrade() -> None:
    ddl.drop(
        "goal_measures",
        "goals",
        "template_areas",
        "appraisal_templates",
        "goal_templates",
        "result_areas",
    )
    op.execute("DROP SCHEMA IF EXISTS mod_perf")
