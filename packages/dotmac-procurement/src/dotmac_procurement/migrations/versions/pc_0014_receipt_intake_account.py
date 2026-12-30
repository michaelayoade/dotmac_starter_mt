"""A receipt line keeps the "received, not yet billed" account it was booked on.

Empty for receipts accepted before: their bill takes the account set today.
"""

import sqlalchemy as sa

from alembic import op

revision = "pc_0014_receipt_intake"
down_revision = "pc_0013_line_project"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"
_TABLE = "goods_receipt_lines"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("intake_account", sa.Uuid(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "intake_account", schema=_SCHEMA)
