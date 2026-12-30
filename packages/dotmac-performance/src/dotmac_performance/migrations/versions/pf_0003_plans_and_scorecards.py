"""pf_0003_plans_and_scorecards: improvement plans with their rows, and
scorecards with theirs.

Revision ID: pf_0003_plans_and_scorecards
Revises: pf_0002_appraisals
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from dotmac_performance.migrations import ddl

revision = "pf_0003_plans_and_scorecards"
down_revision = "pf_0002_appraisals"
branch_labels = None
depends_on = None

_SCHEMA = "mod_perf"

_PLAN = (
    "draft",
    "active",
    "review",
    "longer",
    "improved",
    "escalated",
    "closed",
)
_CAUSE = ("skills", "tools", "workload", "conduct", "personal", "other")


def upgrade() -> None:
    ddl.table(
        "improvement_plans",
        ddl.column("number", sa.String(40)),
        ddl.column("employee_id", sa.Uuid()),
        ddl.column("leader_id", sa.Uuid(), null=True),
        ddl.column("hr_officer_id", sa.Uuid(), null=True),
        ddl.column("appraisal_id", sa.Uuid(), null=True),
        ddl.column("from_day", sa.Date()),
        ddl.column("until_day", sa.Date()),
        ddl.column("concern", sa.Text()),
        ddl.column("cause", sa.String(8)),
        ddl.flag("health_related", False),
        ddl.column("help_given", sa.Text(), null=True),
        ddl.column("longer_until", sa.Date(), null=True),
        ddl.column("longer_why", sa.Text(), null=True),
        ddl.column("result_note", sa.Text(), null=True),
        ddl.column("result_on", sa.Date(), null=True),
        ddl.column("status", sa.String(9)),
        ddl.check("improvement_plans", "period", "until_day >= from_day"),
        ddl.one_of("improvement_plans", "status", *_PLAN),
        ddl.one_of("improvement_plans", "cause", *_CAUSE),
        sa.UniqueConstraint("tenant_id", "number", name="uq_improvement_plans_number"),
        keys=(
            ("employee_id", ddl.EMPLOYEES),
            ("leader_id", ddl.EMPLOYEES),
            ("hr_officer_id", ddl.EMPLOYEES),
            ("appraisal_id", "appraisals"),
        ),
    )
    op.create_index(
        "ix_improvement_plans_employee",
        "improvement_plans",
        ["tenant_id", "employee_id"],
        schema=_SCHEMA,
    )
    ddl.table(
        "improvement_items",
        ddl.column("plan_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("what", sa.String(500)),
        ddl.column("measure", sa.String(500), null=True),
        ddl.column("by_day", sa.Date(), null=True),
        sa.UniqueConstraint(
            "tenant_id", "plan_id", "line", name="uq_improvement_items_line"
        ),
        keys=(("plan_id", "improvement_plans"),),
    )
    ddl.table(
        "improvement_reviews",
        ddl.column("plan_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("held_on", sa.Date()),
        ddl.column("said", sa.Text()),
        sa.UniqueConstraint(
            "tenant_id", "plan_id", "line", name="uq_improvement_reviews_line"
        ),
        keys=(("plan_id", "improvement_plans"),),
    )
    ddl.table(
        "scorecards",
        ddl.column("employee_id", sa.Uuid()),
        ddl.column("from_day", sa.Date()),
        ddl.column("until_day", sa.Date()),
        ddl.column("period_name", sa.String(120)),
        ddl.column("summary", sa.Text(), null=True),
        ddl.amount("total", null=True),
        ddl.amount("change", null=True),
        ddl.column("working", sa.Text(), null=True),
        ddl.column("status", sa.String(5)),
        ddl.check("scorecards", "period", "until_day >= from_day"),
        ddl.one_of("scorecards", "status", "draft", "final"),
        keys=(("employee_id", ddl.EMPLOYEES),),
    )
    op.create_index(
        "ix_scorecards_employee",
        "scorecards",
        ["tenant_id", "employee_id", "until_day"],
        schema=_SCHEMA,
    )
    ddl.table(
        "scorecard_rows",
        ddl.column("scorecard_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("view", sa.String(8)),
        ddl.column("measure", sa.String(200)),
        ddl.amount("target"),
        ddl.amount("result", null=True),
        ddl.column("unit", sa.String(40), null=True),
        ddl.amount("weight"),
        ddl.amount("score", null=True),
        sa.UniqueConstraint(
            "tenant_id", "scorecard_id", "line", name="uq_scorecard_rows_line"
        ),
        keys=(("scorecard_id", "scorecards"),),
    )


def downgrade() -> None:
    ddl.drop(
        "scorecard_rows",
        "scorecards",
        "improvement_reviews",
        "improvement_items",
        "improvement_plans",
    )
