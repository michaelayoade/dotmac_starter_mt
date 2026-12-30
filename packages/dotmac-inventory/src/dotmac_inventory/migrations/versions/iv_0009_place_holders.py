"""A stock place may name its holder: a person, an installer or a vehicle.

Revision ID: iv_0009_place_holders
Revises: iv_0008_price_differences
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0009_place_holders"
down_revision = "iv_0008_price_differences"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_T = "warehouses"
_HOLDERS = ("employee", "installer", "vehicle")
_ONE = " + ".join(f"(CASE WHEN holder_{x} IS NULL THEN 0 ELSE 1 END)" for x in _HOLDERS)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for holder in _HOLDERS:
        op.add_column(
            _T, sa.Column(f"holder_{holder}", sa.Uuid(), nullable=True), schema=_S
        )
        op.create_index(
            f"uq_inventory_warehouses_{holder}",
            _T,
            ["tenant_id", f"holder_{holder}"],
            unique=True,
            schema=_S,
        )
    op.create_check_constraint(
        "ck_inventory_warehouses_one_holder", _T, f"{_ONE} <= 1", schema=_S
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_inventory_warehouses_one_holder", _T, schema=_S, type_="check"
    )
    for holder in reversed(_HOLDERS):
        op.drop_index(f"uq_inventory_warehouses_{holder}", _T, schema=_S)
        op.drop_column(_T, f"holder_{holder}", schema=_S)
