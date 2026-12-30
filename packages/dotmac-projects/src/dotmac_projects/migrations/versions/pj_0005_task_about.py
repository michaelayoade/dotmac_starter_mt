"""What a task is about: any record, named by its kind and id.

Revision ID: pj_0005_task_about
Revises: pj_0004_steps
"""

import sqlalchemy as sa

from alembic import op

revision = "pj_0005_task_about"
down_revision = "pj_0004_steps"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "project_tasks",
        sa.Column("about_kind", sa.String(60), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "project_tasks",
        sa.Column("about_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("project_tasks", "about_id", schema=_SCHEMA)
    op.drop_column("project_tasks", "about_kind", schema=_SCHEMA)
