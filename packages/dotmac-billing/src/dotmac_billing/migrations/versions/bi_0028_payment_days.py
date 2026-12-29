"""Payment days on the terms.

Revision ID: bi_0028_payment_days
Revises: bi_0027_daily_totals
Create Date: 2026-12-26

One nullable column on each terms table of the installation. No row changes; a term
that says nothing takes the company's setting.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0028_payment_days"
down_revision = "bi_0027_daily_totals"
branch_labels = None
depends_on = None


def _tables() -> tuple[str, ...]:
    """Those of the planes this installation has; the others were never made."""
    planes = selected_module_planes("billing")
    tables: tuple[str, ...] = ()
    if ModulePlane.TENANT in planes:
        tables += ("billing_account_terms_versions", "billing_terms_defaults_versions")
    if ModulePlane.PLATFORM in planes:
        tables += (
            "platform_billing_account_terms_versions",
            "platform_billing_terms_defaults_versions",
        )
    return tables


def upgrade() -> None:
    for table in _tables():
        op.add_column(
            table, sa.Column("payment_days", sa.Integer()), schema="mod_billing"
        )
        op.create_check_constraint(
            f"ck_{table}_payment_days",
            table,
            "payment_days IS NULL OR payment_days BETWEEN 0 AND 365",
            schema="mod_billing",
        )


def downgrade() -> None:
    for table in _tables():
        op.drop_column(table, "payment_days", schema="mod_billing")
