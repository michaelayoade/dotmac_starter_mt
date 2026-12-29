"""A bill line without an order may say it buys assets.

Revision ID: pa_0011_asset_lines
Revises: pa_0010_supplier_credits
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0011_asset_lines"
down_revision = "pa_0010_supplier_credits"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_COLUMNS = (
    ("supplier_bills", "asset_note", sa.String(200)),
    ("supplier_bill_lines", "asset_category_id", sa.Uuid()),
    ("supplier_bill_lines", "asset_category_name", sa.String(200)),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, column, kind in _COLUMNS:
        op.add_column(table, sa.Column(column, kind, nullable=True), schema=_S)


def downgrade() -> None:
    used = (
        f"SELECT EXISTS (SELECT 1 FROM {_S}.supplier_bill_lines "  # noqa: S608
        "WHERE asset_category_id IS NOT NULL)"
    )
    if op.get_bind().scalar(sa.text(used)):
        raise RuntimeError("bill lines name asset categories; not dropped")
    for table, column, _kind in reversed(_COLUMNS):
        op.drop_column(table, column, schema=_S)
