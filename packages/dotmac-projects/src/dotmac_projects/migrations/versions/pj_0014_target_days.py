"""How many days a sort of project is given.

Revision ID: pj_0014_target_days
Revises: pj_0013_contractor_key
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pj_0014_target_days"
down_revision = "pj_0013_contractor_key"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "project_types",
        sa.Column("days_to_finish", sa.Integer()),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_project_types_days_to_finish",
        "project_types",
        "days_to_finish >= 1 AND days_to_finish <= 3650",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("project_types", "days_to_finish", schema=_SCHEMA)
