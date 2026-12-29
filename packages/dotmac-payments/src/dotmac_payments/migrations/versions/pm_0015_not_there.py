"""When a provider first said it does not know an ask that is in doubt.

Revision ID: pm_0015_not_there
Revises: pm_0013_purpose_form
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0015_not_there"
down_revision = "pm_0013_purpose_form"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"


def upgrade() -> None:
    op.add_column(
        "payment_intents",
        sa.Column("not_there_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("payment_intents", "not_there_at", schema=_SCHEMA)
