"""A credit line may name the bill line whose price it lowers.

Revision ID: pa_0013_credit_bill_line
Revises: pa_0012_picked_sources
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0013_credit_bill_line"
down_revision = "pa_0012_picked_sources"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_T = "supplier_credit_lines"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(_T, sa.Column("bill_line", sa.Uuid(), nullable=True), schema=_S)
    op.add_column(
        _T, sa.Column("asset_ways", sa.String(4000), nullable=True), schema=_S
    )
    op.create_foreign_key(
        f"fk_{_T}_bill_line",
        _T,
        "supplier_bill_lines",
        ["tenant_id", "bill_line"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{_T}_bill_line", _T, ["tenant_id", "bill_line"], schema=_S)


def downgrade() -> None:
    op.drop_index(f"ix_{_T}_bill_line", _T, schema=_S)
    op.drop_constraint(f"fk_{_T}_bill_line", _T, schema=_S, type_="foreignkey")
    op.drop_column(_T, "asset_ways", schema=_S)
    op.drop_column(_T, "bill_line", schema=_S)
