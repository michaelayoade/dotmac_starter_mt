"""py_0007_loan_created: a staff loan keeps when it was made, so what waits for
approval can be shown oldest first.

Loans made before stay empty: the time is not known.

Revision ID: py_0007_loan_created
Revises: py_0006_payments
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0007_loan_created"
down_revision = "py_0006_payments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    # added without a default, so that rows already there are not dated now
    op.add_column(
        "loans",
        sa.Column("created_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.alter_column("loans", "created_at", server_default=sa.func.now(), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("loans", "created_at", schema=_SCHEMA)
