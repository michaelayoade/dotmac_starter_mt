"""The visit or order a customer device was given on.

Revision ID: pn_0003_device_came_from
Revises: pn_0002_customer_device_kinds
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0003_device_came_from"
down_revision = "pn_0002_customer_device_kinds"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"
_COLUMNS = (
    ("visit_id", sa.Uuid()),
    ("visit_name", sa.String(200)),
    ("order_id", sa.Uuid()),
    ("order_name", sa.String(80)),
)


def upgrade() -> None:
    for name, held in _COLUMNS:
        op.add_column("onts", sa.Column(name, held, nullable=True), schema=_SCHEMA)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("onts", name, schema=_SCHEMA)
