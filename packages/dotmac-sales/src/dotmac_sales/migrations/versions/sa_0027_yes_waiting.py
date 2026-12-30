"""Whose yes was not asked to be confirmed, and why; those past the day's
number wait and are asked later.

Revision ID: sa_0027_yes_waiting
Revises: sa_0026_cancelled_before
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0027_yes_waiting"
down_revision = "sa_0026_cancelled_before"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = "lead_enquiries"
_COLUMNS = ("yes_waiting", "yes_not_asked")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(_TABLE, sa.Column(name, sa.String(20)), schema=_SCHEMA)
    op.create_index(
        "ix_sales_lead_enquiries_waiting",
        _TABLE,
        ["tenant_id", "received_at"],
        schema=_SCHEMA,
        postgresql_where=sa.text("yes_waiting IS NOT NULL"),
    )
    columns = ", ".join(_COLUMNS)
    op.execute(f"GRANT UPDATE ({columns}) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_index("ix_sales_lead_enquiries_waiting", _TABLE, schema=_SCHEMA)
    for name in _COLUMNS:
        op.drop_column(_TABLE, name, schema=_SCHEMA)
