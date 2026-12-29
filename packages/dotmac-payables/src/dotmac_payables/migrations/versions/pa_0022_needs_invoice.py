"""The supplier's term about our visit sheet is only stricter than the company's
setting: "may be booked" becomes "their invoice is needed". A true value turns
from opening into shutting.

Revision ID: pa_0022_needs_invoice
Revises: pa_0021_visit_billing
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "pa_0022_needs_invoice"
down_revision = "pa_0021_visit_billing"
branch_labels = None
depends_on = None

_S = "mod_payables"


def upgrade() -> None:
    op.alter_column(
        "supplier_terms", "books_sheet", new_column_name="needs_invoice", schema=_S
    )


def downgrade() -> None:
    op.alter_column(
        "supplier_terms", "needs_invoice", new_column_name="books_sheet", schema=_S
    )
