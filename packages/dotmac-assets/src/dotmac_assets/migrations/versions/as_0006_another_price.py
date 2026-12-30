"""What a category does with a later bill's difference.

Revision ID: as_0006_another_price
Revises: as_0005_vehicle_fuel
"""

from __future__ import annotations

from alembic import op

revision = "as_0006_another_price"
down_revision = "as_0005_vehicle_fuel"
branch_labels = None
depends_on = None

_TABLE = "mod_assets.asset_categories"


def upgrade() -> None:
    op.execute(
        f"ALTER TABLE {_TABLE} ADD COLUMN another_price VARCHAR(7) "
        "NOT NULL DEFAULT 'cost'"
    )
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT ck_asset_categories_another_price "
        "CHECK (another_price IN ('cost', 'expense'))"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN another_price")
