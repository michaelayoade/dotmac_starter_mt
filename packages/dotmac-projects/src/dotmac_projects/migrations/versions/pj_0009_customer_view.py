"""Whether the customer sees a project, and under what name. Off.

Revision ID: pj_0009_customer_view
Revises: pj_0008_billed_time
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pj_0009_customer_view"
down_revision = "pj_0008_billed_time"
branch_labels = None
depends_on = None

_SCHEMA = "mod_projects"


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column(
            "customer_sees", sa.Boolean(), nullable=False, server_default="false"
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "projects", sa.Column("customer_name", sa.String(200)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("projects", "customer_name", schema=_SCHEMA)
    op.drop_column("projects", "customer_sees", schema=_SCHEMA)
