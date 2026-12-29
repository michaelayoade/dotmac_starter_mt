"""A material line taken back whole is kept with nothing on it.

Revision ID: wo_0008_material_back
Revises: wo_0007_day
"""

from __future__ import annotations

from alembic import op

revision = "wo_0008_material_back"
down_revision = "wo_0007_day"
branch_labels = None
depends_on = None

_TABLE = "mod_workorders.visit_materials"
_CHECK = "visit_materials_quantity_check"


def _quantity(rule: str) -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT {_CHECK}")
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK} CHECK ({rule})")


def upgrade() -> None:
    _quantity("quantity >= 0")


def downgrade() -> None:
    # refused by the table while a line was taken back whole
    _quantity("quantity > 0")
