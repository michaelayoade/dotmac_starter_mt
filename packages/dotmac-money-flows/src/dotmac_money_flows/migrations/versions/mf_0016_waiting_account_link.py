"""A charge waiting links its billing account. The kernel's link column may be
empty; the code that keeps a charge always gives it.

Revision ID: mf_0016_waiting_account_link
Revises: mf_0015_goodwill_on_charge
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "mf_0016_waiting_account_link"
down_revision = "mf_0015_goodwill_on_charge"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    op.alter_column(
        "waiting_charges", "billing_account_id", nullable=True, schema=_SCHEMA
    )


def downgrade() -> None:
    op.alter_column(
        "waiting_charges", "billing_account_id", nullable=False, schema=_SCHEMA
    )
