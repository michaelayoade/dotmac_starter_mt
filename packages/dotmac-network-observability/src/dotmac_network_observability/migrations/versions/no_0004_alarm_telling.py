"""Who an alarm rule tells, and what an alarm has told and who took it.

Revision ID: no_0004_alarm_telling
Revises: no_0003_alarm_under
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "no_0004_alarm_telling"
down_revision = "no_0003_alarm_under"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netobs"
_ALERT = ("told_at", "over_told_at", "taken_at")


def upgrade() -> None:
    for name in _ALERT:
        op.add_column(
            "alerts",
            sa.Column(name, sa.DateTime(timezone=True)),
            schema=_SCHEMA,
        )
    op.add_column("alerts", sa.Column("taken_by", sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        "alarm_rules",
        sa.Column("tell", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column("alarm_rules", sa.Column("told_role", sa.String(80)), schema=_SCHEMA)
    op.add_column(
        "alarm_rules", sa.Column("told_group", sa.String(200)), schema=_SCHEMA
    )


def downgrade() -> None:
    for name in ("told_group", "told_role", "tell"):
        op.drop_column("alarm_rules", name, schema=_SCHEMA)
    for name in (*_ALERT, "taken_by"):
        op.drop_column("alerts", name, schema=_SCHEMA)
