"""A movement may change value alone: a bill's price against the order's.

Revision ID: iv_0008_price_differences
Revises: iv_0007_who_asked
Create Date: 2026-12-26
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0008_price_differences"
down_revision = "iv_0007_who_asked"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_CHECKS = (
    (
        "stock_movements",
        "ck_inventory_movement_quantity_nonzero",
        "quantity_delta <> 0 OR value_delta <> 0",
        "quantity_delta <> 0",
    ),
    (
        "stock_documents",
        "ck_stock_documents_movement",
        "movement IN ('receipt', 'issue', 'transfer', 'count', 'correction', 'price')",
        "movement IN ('receipt', 'issue', 'transfer', 'count', 'correction')",
    ),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, name, now, _ in _CHECKS:
        op.drop_constraint(name, table, schema=_S, type_="check")
        op.create_check_constraint(name, table, now, schema=_S)


def downgrade() -> None:
    for table, name, _, before in _CHECKS:
        op.drop_constraint(name, table, schema=_S, type_="check")
        op.create_check_constraint(name, table, before, schema=_S)
