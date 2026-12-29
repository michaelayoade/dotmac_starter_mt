"""When a service ended while its customer still had the device.

One nullable column. Going back drops it.

Revision ID: pn_0006_service_ended
Revises: pn_0005_retired
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0006_service_ended"
down_revision = "pn_0005_retired"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "onts",
        sa.Column("service_ended_at", sa.DateTime(timezone=True)),
        schema="mod_pon",
    )


def downgrade() -> None:
    op.drop_column("onts", "service_ended_at", schema="mod_pon")
