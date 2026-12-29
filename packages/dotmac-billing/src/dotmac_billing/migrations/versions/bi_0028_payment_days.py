"""Payment days on the terms.

Revision ID: bi_0028_payment_days
Revises: bi_0027_daily_totals
Create Date: 2026-12-26

One nullable column on each of the four terms tables. No row changes; a term
that says nothing takes the company's setting.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bi_0028_payment_days"
down_revision = "bi_0027_daily_totals"
branch_labels = None
depends_on = None

_TABLES = (
    "billing_account_terms_versions",
    "billing_terms_defaults_versions",
    "platform_billing_account_terms_versions",
    "platform_billing_terms_defaults_versions",
)


def upgrade() -> None:
    for table in _TABLES:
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
    for table in _TABLES:
        op.drop_column(table, "payment_days", schema="mod_billing")
