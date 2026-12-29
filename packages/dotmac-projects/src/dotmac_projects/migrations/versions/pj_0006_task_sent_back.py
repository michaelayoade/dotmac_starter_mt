"""Why a handed-in document came back to the person.

Revision ID: pj_0006_task_sent_back
Revises: pj_0005_task_about
"""

import sqlalchemy as sa

from alembic import op

revision = "pj_0006_task_sent_back"
down_revision = "pj_0005_task_about"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "project_tasks",
        sa.Column("sent_back_because", sa.String(400), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("project_tasks", "sent_back_because", schema=_SCHEMA)
