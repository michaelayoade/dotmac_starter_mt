"""pf_0004_meeting_reports: the weekly meeting report, who was there and what is
to do.

Revision ID: pf_0004_meeting_reports
Revises: pf_0003_plans_and_scorecards
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from dotmac_performance.migrations import ddl

revision = "pf_0004_meeting_reports"
down_revision = "pf_0003_plans_and_scorecards"
branch_labels = None
depends_on = None

_SCHEMA = "mod_perf"


def upgrade() -> None:
    ddl.table(
        "meeting_reports",
        ddl.column("number", sa.String(40)),
        ddl.column("department_id", sa.Uuid(), null=True),
        ddl.column("head_id", sa.Uuid(), null=True),
        ddl.column("week", sa.Integer()),
        ddl.column("held_at", sa.DateTime(timezone=True), null=True),
        ddl.column("made_by_id", sa.Uuid(), null=True),
        ddl.column("purpose", sa.Text(), null=True),
        ddl.column("discussed", sa.Text(), null=True),
        ddl.column("decisions", sa.Text(), null=True),
        ddl.column("risks", sa.Text(), null=True),
        ddl.column("next_week", sa.Text(), null=True),
        ddl.column("status", sa.String(9)),
        ddl.one_of("meeting_reports", "status", "draft", "submitted"),
        sa.UniqueConstraint("tenant_id", "number", name="uq_meeting_reports_number"),
        keys=(
            ("department_id", ddl.DEPARTMENTS),
            ("head_id", ddl.EMPLOYEES),
            ("made_by_id", ddl.EMPLOYEES),
        ),
    )
    op.create_index(
        "ix_meeting_reports_department",
        "meeting_reports",
        ["tenant_id", "department_id"],
        schema=_SCHEMA,
    )
    ddl.table(
        "meeting_attendees",
        ddl.column("report_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("employee_id", sa.Uuid(), null=True),
        ddl.column("name", sa.String(200), null=True),
        ddl.column("role", sa.String(120), null=True),
        ddl.column("presence", sa.String(7)),
        ddl.one_of(
            "meeting_attendees",
            "presence",
            "invited",
            "present",
            "absent",
            "excused",
        ),
        sa.UniqueConstraint(
            "tenant_id", "report_id", "line", name="uq_meeting_attendees_line"
        ),
        keys=(("report_id", "meeting_reports"), ("employee_id", ddl.EMPLOYEES)),
    )
    ddl.table(
        "meeting_todos",
        ddl.column("report_id", sa.Uuid()),
        ddl.column("line", sa.Integer()),
        ddl.column("what", sa.String(500)),
        ddl.column("who_id", sa.Uuid(), null=True),
        ddl.column("before", sa.Date(), null=True),
        ddl.column("status", sa.String(4)),
        ddl.one_of("meeting_todos", "status", "open", "done"),
        sa.UniqueConstraint(
            "tenant_id", "report_id", "line", name="uq_meeting_todos_line"
        ),
        keys=(("report_id", "meeting_reports"), ("who_id", ddl.EMPLOYEES)),
    )


def downgrade() -> None:
    ddl.drop("meeting_todos", "meeting_attendees", "meeting_reports")
