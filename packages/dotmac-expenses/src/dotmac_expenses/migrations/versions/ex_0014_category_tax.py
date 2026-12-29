"""A category may name the tax whose VAT on a receipt is deducted.

Revision ID: ex_0014_category_tax
Revises: ex_0013_secondary_step

Kept categories name none. Where the tax register is composed, VAT on their
receipts is then cost until a category names its tax.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0014_category_tax"
down_revision = "ex_0013_secondary_step"
branch_labels = None
depends_on = None

_TABLE = "expense_categories"
_SCHEMA = "mod_expenses"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("tax_code", sa.Uuid()), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("tax_code_name", sa.String(200)), schema=_SCHEMA)


def downgrade() -> None:
    for column in ("tax_code_name", "tax_code"):
        op.drop_column(_TABLE, column, schema=_SCHEMA)
