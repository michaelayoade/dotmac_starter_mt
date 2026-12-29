"""A bill and a credit say why their rate is not the day's.

Revision ID: pa_0014_rate_reason
Revises: pa_0013_credit_bill_line
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0014_rate_reason"
down_revision = "pa_0013_credit_bill_line"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_TABLES = ("supplier_bills", "supplier_credits")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table in _TABLES:
        op.add_column(
            table, sa.Column("rate_reason", sa.String(240), nullable=True), schema=_S
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_column(table, "rate_reason", schema=_S)
