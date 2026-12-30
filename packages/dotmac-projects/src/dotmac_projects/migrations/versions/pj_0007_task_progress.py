"""How much of a task is done; a dependency is a record that can be imported.

Revision ID: pj_0007_task_progress
Revises: pj_0006_task_sent_back
"""

import sqlalchemy as sa

from alembic import op

revision = "pj_0007_task_progress"
down_revision = "pj_0006_task_sent_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "project_tasks",
        sa.Column("percent_done", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_project_tasks_percent_done",
        "project_tasks",
        "percent_done BETWEEN 0 AND 100",
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_project_task_dependencies_tenant_id_id",
        "project_task_dependencies",
        ["tenant_id", "id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_project_task_dependencies_tenant_id_id",
        "project_task_dependencies",
        schema=_SCHEMA,
    )
    op.drop_constraint("ck_project_tasks_percent_done", "project_tasks", schema=_SCHEMA)
    op.drop_column("project_tasks", "percent_done", schema=_SCHEMA)
