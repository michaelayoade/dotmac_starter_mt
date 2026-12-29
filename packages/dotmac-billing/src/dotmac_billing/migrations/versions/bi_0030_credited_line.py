"""Which line of an invoice a line of a credit note takes off.

Revision ID: bi_0030_credited_line
Revises: bi_0029_another_payment

One nullable column on the lines, written only when the line is inserted.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bi_0030_credited_line"
down_revision = "bi_0029_another_payment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("document_lines", "platform_document_lines"):
        op.add_column(
            table,
            sa.Column("credits_line_id", sa.Uuid(), nullable=True),
            schema="mod_billing",
        )


def downgrade() -> None:
    for table in ("document_lines", "platform_document_lines"):
        op.drop_column(table, "credits_line_id", schema="mod_billing")
