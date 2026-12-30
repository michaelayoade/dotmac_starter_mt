"""A lead keeps its follow-up task and the day somebody was last in touch.

Revision ID: sa_0008_lead_follow_up
Revises: sa_0007_installation_line
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0008_lead_follow_up"
down_revision = "sa_0007_installation_line"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("last_contact_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "leads",
        sa.Column("follow_up_task_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("leads", "follow_up_task_id", schema=_SCHEMA)
    op.drop_column("leads", "last_contact_at", schema=_SCHEMA)
