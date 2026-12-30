"""The day a person left a project; the membership stays.

Revision ID: pj_0010_member_left
Revises: pj_0009_customer_view
"""

import sqlalchemy as sa

from alembic import op

revision = "pj_0010_member_left"
down_revision = "pj_0009_customer_view"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "project_members",
        sa.Column("left_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("project_members", "left_on", schema=_SCHEMA)
