"""Which items of another application's stock are for field work.

Revision ID: iv_0017_other_stock_usable
Revises: iv_0015_stock_between_apps
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0017_other_stock_usable"
down_revision = "iv_0015_stock_between_apps"
branch_labels = None
depends_on = None

_S = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        "other_stock",
        sa.Column("usable", sa.Boolean(), nullable=False, server_default="false"),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("other_stock", "usable", schema=_S)
