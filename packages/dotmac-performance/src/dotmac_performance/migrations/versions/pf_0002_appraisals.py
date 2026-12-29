"""pf_0002_appraisals: appraisal rounds, appraisals, their result areas and the
feedback asked of others.

Revision ID: pf_0002_appraisals
Revises: pf_0001_lists_and_goals
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from dotmac_performance.migrations import ddl

revision = "pf_0002_appraisals"
down_revision = "pf_0001_lists_and_goals"
branch_labels = None
depends_on = None

_SCHEMA = "mod_perf"

_ROUND = ("draft", "open", "review", "calibration", "done", "cancelled")
_APPRAISAL = (
    "draft",
    "self_assessment",
    "manager_review",
    "final_talk",
    "completed",
    "cancelled",
)


def upgrade() -> None:
    ddl.table(
        "appraisal_rounds",
        ddl.column("code", sa.String(40)),
        ddl.column("name", sa.String(160)),
        ddl.column("description", sa.Text(), null=True),
        ddl.column("judged_from", sa.Date()),
        ddl.column("judged_until", sa.Date()),
        ddl.column("runs_from", sa.Date()),
        ddl.column("runs_until", sa.Date()),
        ddl.column("self_due", sa.Date(), null=True),
        ddl.column("manager_due", sa.Date(), null=True),
        ddl.column("final_due", sa.Date(), null=True),
        ddl.flag("with_probation", False),
        ddl.column("months_of_service", sa.Integer(), null=True),
        ddl.column("year", sa.Integer(), null=True),
        ddl.column("quarter", sa.Integer(), null=True),
        ddl.column("earlier_round_id", sa.Uuid(), null=True),
        ddl.column("template_id", sa.Uuid(), null=True),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("job_title_id", sa.Uuid(), null=True),
        ddl.column("status", sa.String(11)),
        ddl.check(
            "appraisal_rounds",
            "period",
            "runs_until >= runs_from AND judged_until >= judged_from",
        ),
        ddl.one_of("appraisal_rounds", "status", *_ROUND),
        sa.UniqueConstraint("tenant_id", "code", name="uq_appraisal_rounds_code"),
        keys=(
            ("earlier_round_id", "appraisal_rounds"),
            ("template_id", "appraisal_templates"),
            ("department_id", ddl.DEPARTMENTS),
            ("job_title_id", ddl.JOB_TITLES),
        ),
    )
    ddl.table(
        "appraisals",
        ddl.column("employee_id", sa.Uuid()),
        ddl.column("employee_name", sa.String(200)),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("round_id", sa.Uuid()),
        ddl.column("round_name", sa.String(160)),
        ddl.column("template_id", sa.Uuid()),
        ddl.column("reviewer_id", sa.Uuid(), null=True),
        ddl.column("highest", sa.Integer()),
        ddl.column("self_date", sa.Date(), null=True),
        ddl.amount("self_score", null=True),
        ddl.column("self_summary", sa.Text(), null=True),
        ddl.column("achievements", sa.Text(), null=True),
        ddl.column("difficulties", sa.Text(), null=True),
        ddl.column("wishes", sa.Text(), null=True),
        ddl.column("manager_date", sa.Date(), null=True),
        ddl.amount("manager_score", null=True),
        ddl.column("manager_summary", sa.Text(), null=True),
        ddl.column("advice", sa.Text(), null=True),
        ddl.column("talk_date", sa.Date(), null=True),
        ddl.column("talk_notes", sa.Text(), null=True),
        ddl.amount("final_score", null=True),
        ddl.column("rating", sa.Integer(), null=True),
        ddl.column("rating_label", sa.String(80), null=True),
        ddl.column("working", sa.Text(), null=True),
        ddl.column("reward_note", sa.Text(), null=True),
        ddl.column("done_on", sa.Date(), null=True),
        ddl.column("status", sa.String(15)),
        ddl.one_of("appraisals", "status", *_APPRAISAL),
        sa.UniqueConstraint(
            "tenant_id", "round_id", "employee_id", name="uq_appraisals_once"
        ),
        keys=(
            ("employee_id", ddl.EMPLOYEES),
            ("department_id", ddl.DEPARTMENTS),
            ("round_id", "appraisal_rounds"),
            ("template_id", "appraisal_templates"),
            ("reviewer_id", ddl.EMPLOYEES),
        ),
    )
    op.create_index(
        "ix_appraisals_employee",
        "appraisals",
        ["tenant_id", "employee_id"],
        schema=_SCHEMA,
    )
    ddl.table(
        "appraisal_areas",
        ddl.column("appraisal_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("result_area_id", sa.Uuid()),
        ddl.column("area_name", sa.String(160)),
        ddl.amount("weight"),
        ddl.column("goal_id", sa.Uuid(), null=True),
        ddl.column("result", sa.String(2000), null=True),
        ddl.amount("self_mark", null=True),
        ddl.column("self_words", sa.Text(), null=True),
        ddl.amount("manager_score", null=True),
        ddl.column("manager_words", sa.Text(), null=True),
        ddl.amount("final_score", null=True),
        sa.UniqueConstraint(
            "tenant_id", "appraisal_id", "line", name="uq_appraisal_areas_line"
        ),
        keys=(
            ("appraisal_id", "appraisals"),
            ("result_area_id", "result_areas"),
            ("goal_id", "goals"),
        ),
    )
    ddl.table(
        "appraisal_feedback",
        ddl.column("appraisal_id", sa.Uuid()),
        ddl.column("from_employee_id", sa.Uuid()),
        ddl.column("about", sa.String(200)),
        ddl.column("relation", sa.String(6)),
        ddl.amount("score", null=True),
        ddl.column("strong_points", sa.Text(), null=True),
        ddl.column("better", sa.Text(), null=True),
        ddl.column("remarks", sa.Text(), null=True),
        ddl.flag("anonymous", False),
        ddl.column("status", sa.String(5)),
        ddl.one_of("appraisal_feedback", "status", "asked", "sent"),
        sa.UniqueConstraint(
            "tenant_id",
            "appraisal_id",
            "from_employee_id",
            name="uq_appraisal_feedback_once",
        ),
        keys=(
            ("appraisal_id", "appraisals"),
            ("from_employee_id", ddl.EMPLOYEES),
        ),
    )


def downgrade() -> None:
    ddl.drop(
        "appraisal_feedback",
        "appraisal_areas",
        "appraisals",
        "appraisal_rounds",
    )
