"""Who typed a pay-back account; a payment that bounced under a request.

Revision ID: mf_0009_pay_back_bounce
Revises: mf_0008_pay_back

Three nullable columns. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0009_pay_back_bounce"
down_revision = "mf_0008_pay_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"
_TABLE = "credit_pay_backs"


def upgrade() -> None:
    for column in (
        sa.Column("account_set_by", sa.String(160), nullable=True),
        sa.Column("bounced_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    op.add_column(
        "credit_pay_back_lines",
        sa.Column("bounced_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    raise RuntimeError("requests to pay money back are never changed back")
