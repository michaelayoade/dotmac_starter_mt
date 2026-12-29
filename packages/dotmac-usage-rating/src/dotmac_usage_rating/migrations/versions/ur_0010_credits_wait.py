"""ur_0010_credits_wait: a credit that was approved and not given waits again.

A person's press now gives the credit note in the same save, and nothing gives
one later. What an earlier version left approved, or to look at, carries no
amount anybody saw: it goes back to a person, who is shown the amount. Who had
said yes stays on the row.

Revision ID: ur_0010_credits_wait
Revises: ur_0009_month_settled
"""

from __future__ import annotations

from alembic import op

revision = "ur_0010_credits_wait"
down_revision = "ur_0009_month_settled"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # every company's rows: the migrator has none as its own
    op.execute("ALTER TABLE mod_usage_rate.usage_credits NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        "UPDATE mod_usage_rate.usage_credits SET state = 'waiting' "
        "WHERE state IN ('approved', 'to_look_at');"
    )
    op.execute("ALTER TABLE mod_usage_rate.usage_credits FORCE ROW LEVEL SECURITY;")


def downgrade() -> None:
    """Nothing to undo: which rows waited before is not kept, and a waiting
    credit is right for every version."""
