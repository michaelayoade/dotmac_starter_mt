"""Record which approval run is deciding an expense request.

Revision ID: ex_0004_request_approval_run
Revises: ex_0003_claim_approval_run

Additive: one nullable column, existing rows unchanged, no foreign key across
module schemas (ADR-0024).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0004_request_approval_run"
down_revision = "ex_0003_claim_approval_run"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "expense_requests",
        sa.Column("approval_run_id", sa.Uuid(), nullable=True),
        schema="mod_expenses",
    )


def downgrade() -> None:
    op.drop_column("expense_requests", "approval_run_id", schema="mod_expenses")
