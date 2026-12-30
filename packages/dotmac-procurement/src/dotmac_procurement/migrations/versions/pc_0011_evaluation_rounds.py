"""A choice of quote sent back is kept; another round may follow.

Revision ID: pc_0011_evaluation_rounds
Revises: pc_0010_return_approval

The database already refuses deleting an evaluation. The way back fails where a
request has had more than one round: nothing is removed to make it fit.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0011_evaluation_rounds"
down_revision = "pc_0010_return_approval"
branch_labels = None
depends_on = None

_TABLE = "bid_evaluations"
_SCHEMA = "mod_procurement"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("set_aside_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.drop_constraint(
        "uq_bid_evaluations_tenant_event", _TABLE, schema=_SCHEMA, type_="unique"
    )
    op.create_index(
        "uq_bid_evaluations_standing",
        _TABLE,
        ["tenant_id", "event_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("set_aside_at IS NULL"),
    )


def downgrade() -> None:
    op.create_unique_constraint(
        "uq_bid_evaluations_tenant_event",
        _TABLE,
        ["tenant_id", "event_id"],
        schema=_SCHEMA,
    )
    op.drop_index("uq_bid_evaluations_standing", _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "set_aside_at", schema=_SCHEMA)
