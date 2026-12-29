"""The ticket a credit note came from.

Revision ID: bi_0032_credit_ticket
Revises: bi_0031_control_figures

One nullable column on the documents, written only when the document is made.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bi_0032_credit_ticket"
down_revision = "bi_0031_control_figures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("documents", "platform_documents"):
        op.add_column(
            table,
            sa.Column("ticket_id", sa.Uuid(), nullable=True),
            schema="mod_billing",
        )


def downgrade() -> None:
    for table in ("documents", "platform_documents"):
        op.drop_column(table, "ticket_id", schema="mod_billing")
