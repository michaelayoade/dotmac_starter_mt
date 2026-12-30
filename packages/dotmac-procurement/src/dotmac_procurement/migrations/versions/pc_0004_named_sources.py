"""A request to buy names the material request it came from.

Revision ID: pc_0004_named_sources
Revises: pc_0003_asset_lines, pc_0003_vendor_work
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0004_named_sources"
# joins the two third steps the line holds
down_revision = ("pc_0003_asset_lines", "pc_0003_vendor_work")
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_T = "purchase_requisitions"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        _T, sa.Column("material_request_id", sa.Uuid(), nullable=True), schema=_S
    )
    op.add_column(
        _T,
        sa.Column("material_request_name", sa.String(40), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column(_T, "material_request_name", schema=_S)
    op.drop_column(_T, "material_request_id", schema=_S)
