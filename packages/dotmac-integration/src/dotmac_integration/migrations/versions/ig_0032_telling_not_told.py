"""How many happenings were not told while a new address waited.

Revision ID: ig_0032_telling_not_told
Revises: ig_0031_telling_target
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0032_telling_not_told"
down_revision = "ig_0031_telling_target"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_record_subscriptions"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("not_told", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "not_told", schema=_SCHEMA)
