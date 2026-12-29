"""A quote line may name a stock item and an asset category.

Revision ID: pc_0006_quote_goods
Revises: pc_0005_asset_pieces
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0006_quote_goods"
down_revision = "pc_0005_asset_pieces"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_T = "sourcing_event_lines"
_COLUMNS = (
    ("item_id", sa.Uuid()),
    ("asset_category_id", sa.Uuid()),
    ("asset_category_name", sa.String(200)),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for name, kind in _COLUMNS:
        op.add_column(_T, sa.Column(name, kind, nullable=True), schema=_S)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column(_T, name, schema=_S)
