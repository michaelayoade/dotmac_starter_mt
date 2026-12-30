"""A changed address stops a connection's tellings until somebody confirms it.

Revision ID: ig_0031_telling_target
Revises: ig_0034_source_marks
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0031_telling_target"
down_revision = "ig_0034_source_marks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_record_subscriptions"
_MOMENT = sa.DateTime(timezone=True)
_COLUMNS = (
    ("address_changed_at", _MOMENT),
    ("new_address", sa.String(300)),
    ("confirmed_at", _MOMENT),
    ("confirmed_by_name", sa.String(200)),
)


def upgrade() -> None:
    for name, held in _COLUMNS:
        op.add_column(_TABLE, sa.Column(name, held, nullable=True), schema=_SCHEMA)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
