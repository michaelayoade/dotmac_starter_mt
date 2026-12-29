"""A claim waiting for approval may come back to a draft: sent back, its approval
ended, or nobody decided in time.

Revision ID: ex_0020_claim_returned
Revises: ex_0019_refund_parts

The guard of ex_0001 allowed a submitted claim to be approved, rejected or
cancelled only, so every return was refused by the database. Downgrading puts the
old guard back; drafts already returned stay drafts.
"""

from __future__ import annotations

from alembic import op

revision = "ex_0020_claim_returned"
down_revision = "ex_0019_refund_parts"
branch_labels = None
depends_on = None

_SUBMITTED_TO = "'approved', 'rejected', 'cancelled'"


def _guard(submitted_to: str) -> None:
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION mod_expenses.guard_expense_claim_transition()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = OLD.status THEN RETURN NEW; END IF;
            IF (OLD.status = 'draft' AND NEW.status IN ('submitted', 'cancelled'))
               OR (OLD.status = 'submitted' AND NEW.status IN ({submitted_to}))
               OR (OLD.status = 'rejected' AND NEW.status = 'draft')
               OR (OLD.status = 'approved' AND NEW.status = 'approval_withdrawn') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'invalid expense claim transition % -> %', OLD.status, NEW.status;
        END;
        $$;
        """
    )


def upgrade() -> None:
    _guard(f"{_SUBMITTED_TO}, 'draft'")


def downgrade() -> None:
    _guard(_SUBMITTED_TO)
