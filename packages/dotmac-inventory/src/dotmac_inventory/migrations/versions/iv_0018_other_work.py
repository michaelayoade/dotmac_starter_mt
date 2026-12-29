"""A material request may name a job of the other application.

Revision ID: iv_0018_other_work
Revises: iv_0017_other_stock_usable
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0018_other_work"
down_revision = "iv_0017_other_stock_usable"
branch_labels = None
depends_on = None

_S = "mod_inventory"
_NEW = (
    ("other_work_name", sa.String(200)),
    ("other_work_state", sa.String(11)),
    ("other_work_connection", sa.Uuid()),
    ("other_work_kind", sa.String(20)),
    ("other_work_id", sa.String(64)),
    ("other_work_number", sa.String(60)),
)


def upgrade() -> None:
    for name, type_ in _NEW:
        op.add_column(
            "material_requests", sa.Column(name, type_, nullable=True), schema=_S
        )


def downgrade() -> None:
    for name, _ in reversed(_NEW):
        op.drop_column("material_requests", name, schema=_S)
