"""Payables drops the copies it kept of what our own employees earned per visit
(D-1733). The amount stays on the visit, for whoever may read earnings there.

Dropped: a row that stands as salary, or whose approval was taken back and that
holds no supplier, where it is not on a bill now and nobody said anything about
one. A visit of another application is left alone: its amount stands there, not
on a visit here.

Revision ID: pa_0033_own_visit_copies
Revises: pa_0032_contractor_former
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "pa_0033_own_visit_copies"
down_revision = "pa_0032_contractor_former"
branch_labels = None
depends_on = None

_TABLE = "mod_payables.supplier_visits"
#: The rows this step drops. Own staff whose approval was taken back: no refresh
#: removes them.
_COPIES = f"""
DELETE FROM {_TABLE}
WHERE (standing = 'salary' OR (standing = 'not_approved' AND supplier IS NULL))
  AND bill_id IS NULL AND carried_by IS NULL AND said_bill IS NULL
  AND said_at IS NULL AND application IS NULL
"""


def upgrade() -> None:
    # the forced row policy binds the owner too: lifted for this statement, in
    # the same transaction, or nothing would be dropped
    op.execute(f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(_COPIES)
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    """The copies are not made again: the amounts are on the visits."""
