"""An alarm may hang under another's.

Revision ID: no_0003_alarm_under
Revises: no_0002_monitoring
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "no_0003_alarm_under"
down_revision = "no_0002_monitoring"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netobs"


def upgrade() -> None:
    op.add_column("alerts", sa.Column("under_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_netobs_alerts_under",
        "alerts",
        "alerts",
        ["tenant_id", "under_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_netobs_alerts_under", "alerts", ["tenant_id", "under_id"], schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_index("ix_netobs_alerts_under", "alerts", schema=_SCHEMA)
    op.drop_constraint(
        "fk_netobs_alerts_under", "alerts", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column("alerts", "under_id", schema=_SCHEMA)
