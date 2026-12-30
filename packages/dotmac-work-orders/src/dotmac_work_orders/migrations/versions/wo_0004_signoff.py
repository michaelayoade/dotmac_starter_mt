"""What the customer said about the finished work.

Revision ID: wo_0004_signoff
Revises: wo_0003_project_and_steps
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0004_signoff"
down_revision = "wo_0003_project_and_steps"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"
_COLUMNS = (
    ("signoff", sa.String(10)),
    ("signed_name", sa.String(120)),
    ("signed_at", sa.DateTime(timezone=True)),
    ("signoff_reason", sa.String(255)),
    ("signoff_by", sa.String(20)),
)


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.add_column("work_orders", sa.Column(name, type_), schema=_SCHEMA)


def downgrade() -> None:
    for name, _type in reversed(_COLUMNS):
        op.drop_column("work_orders", name, schema=_SCHEMA)
