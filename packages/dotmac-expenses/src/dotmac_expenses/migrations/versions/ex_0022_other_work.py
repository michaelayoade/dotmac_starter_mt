"""A claim line may name a job of the other application, and a submitted line
keeps it.

Revision ID: ex_0022_other_work
Revises: ex_0020_claim_returned

The guard of submitted lines now also holds the six new columns, and visit,
project, vehicle and VAT, which it did not compare (D-1435). Stronger only.
Downgrading puts the guard of ex_0009 back and drops the columns with what they
hold.
"""

from __future__ import annotations

from alembic import op

revision = "ex_0022_other_work"
down_revision = "ex_0020_claim_returned"
branch_labels = None
depends_on = None

_S = "mod_expenses"
_NEW = (
    ("other_work_name", "varchar(200)"),
    ("other_work_state", "varchar(11)"),
    ("other_work_connection", "uuid"),
    ("other_work_kind", "varchar(20)"),
    ("other_work_id", "varchar(64)"),
    ("other_work_number", "varchar(60)"),
)
#: What may be null is compared with IS NOT DISTINCT FROM.
_ALSO = (
    "visit_id",
    "project_id",
    "vehicle_id",
    "tax_amount",
    *(name for name, _ in _NEW),
)


def _guard(also: tuple[str, ...]) -> None:
    held = "".join(
        f"\n                   AND NEW.{name} IS NOT DISTINCT FROM OLD.{name}"
        for name in also
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {_S}.guard_submitted_expense_line()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            parent_status text;
        BEGIN
            SELECT status INTO parent_status
            FROM {_S}.expense_claims
            WHERE tenant_id = COALESCE(NEW.tenant_id, OLD.tenant_id)
              AND id = COALESCE(NEW.claim_id, OLD.claim_id);
            IF parent_status IS DISTINCT FROM 'draft' THEN
                IF TG_OP = 'UPDATE'
                   AND parent_status = 'submitted'
                   AND NEW.tenant_id = OLD.tenant_id
                   AND NEW.id = OLD.id
                   AND NEW.claim_id = OLD.claim_id
                   AND NEW.category_id = OLD.category_id
                   AND NEW.sequence = OLD.sequence
                   AND NEW.description = OLD.description
                   AND NEW.claimed_amount = OLD.claimed_amount
                   AND NEW.expense_date = OLD.expense_date
                   AND NEW.vendor_name IS NOT DISTINCT FROM OLD.vendor_name
                   AND NEW.notes IS NOT DISTINCT FROM OLD.notes
                   AND NEW.created_at = OLD.created_at{held} THEN
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'submitted expense claim lines are immutable';
            END IF;
            RETURN COALESCE(NEW, OLD);
        END;
        $$;
        """
    )


def upgrade() -> None:
    added = ", ".join(f"ADD COLUMN {name} {type_}" for name, type_ in _NEW)
    op.execute(f"ALTER TABLE {_S}.expense_claim_lines {added}")
    _guard(_ALSO)


def downgrade() -> None:
    _guard(())
    dropped = ", ".join(f"DROP COLUMN {name}" for name, _ in _NEW)
    op.execute(f"ALTER TABLE {_S}.expense_claim_lines {dropped}")
