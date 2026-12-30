"""ur_0007_set_aside: a person's word that a rated use is not to be charged.

Revision ID: ur_0007_set_aside
Revises: ur_0006_part_month
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0007_set_aside"
down_revision = "ur_0006_part_month"
branch_labels = None
depends_on = None

_S = "mod_usage_rate"
_T = "rated_usage_obligations"


def upgrade() -> None:
    for name, kind in (
        ("set_aside_at", sa.DateTime(timezone=True)),
        ("set_aside_why", sa.String(400)),
        ("set_aside_by", sa.Uuid()),
    ):
        op.add_column(_T, sa.Column(name, kind), schema=_S)


def downgrade() -> None:
    for name in ("set_aside_by", "set_aside_why", "set_aside_at"):
        op.drop_column(_T, name, schema=_S)
