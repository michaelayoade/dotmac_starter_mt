"""A move keeps what was said of coverage at the new address.

Revision ID: sch_0005_move_coverage
Revises: sch_0004_add_on_requests
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sch_0005_move_coverage"
down_revision = "sch_0004_add_on_requests"
branch_labels = None
depends_on = None

_SCHEMA = "mod_servicechanges"
_TABLE = "service_change_requests"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("coverage_said", sa.String(255), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "coverage_said", schema=_SCHEMA)
