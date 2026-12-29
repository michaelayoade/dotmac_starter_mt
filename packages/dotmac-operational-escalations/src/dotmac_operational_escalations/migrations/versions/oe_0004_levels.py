"""oe_0004_levels: a policy's levels and how often; how far each was told.

Revision ID: oe_0004_levels
Revises: oe_0003_record_removal
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "oe_0004_levels"
down_revision = "oe_0003_record_removal"
branch_labels = None
depends_on = None

_SCHEMA = "mod_escalations"
_VERSIONS = "escalation_policy_versions"
_INSTANCES = "escalation_instances"


def _number(name: str, start: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text(start))


def upgrade() -> None:
    op.add_column(
        _VERSIONS,
        sa.Column(
            "levels",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        schema=_SCHEMA,
    )
    op.add_column(_VERSIONS, _number("repeat_hours", "24"), schema=_SCHEMA)
    op.add_column(_INSTANCES, _number("told_level", "0"), schema=_SCHEMA)
    op.add_column(_INSTANCES, _number("told_round", "0"), schema=_SCHEMA)
    op.add_column(
        _INSTANCES, sa.Column("told_at", sa.DateTime(timezone=True)), schema=_SCHEMA
    )
    op.add_column(
        _INSTANCES,
        sa.Column("nobody", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("nobody", "told_at", "told_round", "told_level"):
        op.drop_column(_INSTANCES, name, schema=_SCHEMA)
    for name in ("repeat_hours", "levels"):
        op.drop_column(_VERSIONS, name, schema=_SCHEMA)
