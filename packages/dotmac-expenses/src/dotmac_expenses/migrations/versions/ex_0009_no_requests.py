"""Expense requests go: nothing ever made one.

Revision ID: ex_0009_no_requests
Revises: ex_0008_line_names

Refuses while any request, or a policy rule for requests, is kept. Downgrading
is restoring the backup: there is nothing to bring back but empty tables.
"""

from __future__ import annotations

from alembic import op

revision = "ex_0009_no_requests"
down_revision = "ex_0008_line_names"
branch_labels = None
depends_on = None

_S = "mod_expenses"
_COUNTED = ("expense_requests", "expense_request_lines", "expense_policy_rules")
_SUBJECTS = ("expense_policy_evaluations", "expense_lifecycle_events")


def upgrade() -> None:
    # every company's rows: forced row security would hide them from the owner,
    # and a count of nothing would let the rows be dropped
    for table in _COUNTED:
        op.execute(f"ALTER TABLE {_S}.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM {_S}.expense_requests)
               OR EXISTS (SELECT 1 FROM {_S}.expense_request_lines)
               OR EXISTS (
                   SELECT 1 FROM {_S}.expense_policy_rules WHERE target = 'request'
               )
            THEN
                RAISE EXCEPTION
                    'expense requests or rules for them are kept; nothing changed';
            END IF;
        END $$;
        """
    )
    op.execute(f"ALTER TABLE {_S}.expense_policy_rules FORCE ROW LEVEL SECURITY")

    # the claim-line guard without its request half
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
                   AND NEW.created_at = OLD.created_at THEN
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'submitted expense claim lines are immutable';
            END IF;
            RETURN COALESCE(NEW, OLD);
        END;
        $$;
        """
    )

    op.execute(
        f"ALTER TABLE {_S}.expense_claims "
        "DROP CONSTRAINT fk_expense_claims_request, "
        "DROP CONSTRAINT uq_expense_claims_tenant_request, "
        "DROP COLUMN request_id"
    )
    for table in _SUBJECTS:
        short = table.removeprefix("expense_")
        op.execute(
            f"ALTER TABLE {_S}.{table} "
            f"DROP CONSTRAINT ck_expense_{short}_one_subject, "
            f"DROP CONSTRAINT fk_expense_{short}_request"
        )
    op.execute(
        f"ALTER TABLE {_S}.expense_policy_evaluations "
        "DROP CONSTRAINT fk_expense_policy_evaluations_request_line, "
        "DROP COLUMN request_id, DROP COLUMN request_line_id"
    )
    op.execute(f"ALTER TABLE {_S}.expense_lifecycle_events DROP COLUMN request_id")
    # NOT VALID is not wanted: every kept row must name its claim
    for table in _SUBJECTS:
        short = table.removeprefix("expense_")
        op.execute(
            f"ALTER TABLE {_S}.{table} ADD CONSTRAINT "
            f"ck_expense_{short}_one_subject CHECK (claim_id IS NOT NULL)"
        )
    op.execute(
        f"ALTER TABLE {_S}.expense_policy_rules "
        "DROP CONSTRAINT expense_policy_target, "
        "ADD CONSTRAINT expense_policy_target CHECK (target IN ('claim'))"
    )

    op.execute(f"DROP TABLE {_S}.expense_request_lines")
    op.execute(f"DROP TABLE {_S}.expense_requests")
    op.execute(f"DROP FUNCTION {_S}.guard_expense_request_transition()")


def downgrade() -> None:
    raise RuntimeError("restore the backup taken before ex_0009_no_requests")
