"""Telling an outside address on a schedule: how often, and the last run.

Revision ID: ig_0030_scheduled_telling
Revises: ig_0029_record_telling
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0030_scheduled_telling"
down_revision = "ig_0029_record_telling"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_record_subscriptions"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("every_hours", sa.Integer(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE,
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("last_change_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "tenant_record_sends",
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_tenant_record_subscriptions_every",
        _TABLE,
        "(on_event = 'schedule') = (every_hours IS NOT NULL) "
        "AND coalesce(every_hours, 1) BETWEEN 1 AND 8760",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint("ck_tenant_record_subscriptions_every", _TABLE, schema=_SCHEMA)
    op.drop_column("tenant_record_sends", "changed_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "last_change_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "last_run_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "every_hours", schema=_SCHEMA)
