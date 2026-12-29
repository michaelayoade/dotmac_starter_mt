"""The area picked with a typed new address.

Revision ID: sch_0003_typed_moves
Revises: sch_0003_role_rights
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sch_0003_typed_moves"
down_revision = "sch_0003_role_rights"
branch_labels = None
depends_on = None

_SCHEMA = "mod_servicechanges"
_TABLE = "service_change_requests"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("proposed_area_id", sa.String(36), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "proposed_area_id", schema=_SCHEMA)
