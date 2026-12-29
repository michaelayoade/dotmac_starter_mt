"""On each company account, the day it was compared with the bank up to.

Revision ID: bk_0015_compared_until
Revises: bk_0014_turned_down

Two empty columns. No row changes. The kernel's table of restores, which a bank
file asks, is required and proven.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bk_0015_compared_until"
down_revision = "bk_0014_turned_down"
branch_labels = None

MODULE_CODE = "banking"
COMMON_REQUIRES = ("app_restores.v1",)

depends_on = resolve_depends_on(COMMON_REQUIRES, module=MODULE_CODE)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    op.add_column(
        "bank_accounts",
        sa.Column("compared_until", sa.Date(), nullable=True),
        schema="mod_banking",
    )
    op.add_column(
        "bank_accounts",
        sa.Column("compared_at", sa.DateTime(timezone=True), nullable=True),
        schema="mod_banking",
    )


def downgrade() -> None:
    op.drop_column("bank_accounts", "compared_at", schema="mod_banking")
    op.drop_column("bank_accounts", "compared_until", schema="mod_banking")
