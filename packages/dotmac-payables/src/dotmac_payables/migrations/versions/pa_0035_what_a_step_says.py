"""The table takes what approving and paying a payment say about it.

It refused every change but the step's own words, so a payment to a supplier with
a bank account could not be approved, and one the bank paid on another day or
from another account could not be recorded. The account paid to is said at
approval only; the day, the account paid from and the reference as it is compared
(`pa_0036`) when the money leaves only.

Revision ID: pa_0035_what_a_step_says
Revises: pa_0034_what_was_answered
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op

revision = "pa_0035_what_a_step_says"
down_revision = "pa_0034_what_was_answered"
branch_labels = None
depends_on = None

_BEFORE = """
        CREATE OR REPLACE FUNCTION mod_payables.protect_supplier_payment()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE lifecycle text[] := ARRAY['status','approval_reference','approved_by',
          'approved_at','bank_reference','recorded_by','recorded_at','cancelled_by',
          'cancelled_at','cancel_reason','updated_at','reversed_by','reversed_at',
          'reversal_reason','reversal_date'];
        BEGIN
          IF TG_OP='DELETE' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payments are never deleted';
          END IF;
          IF TG_OP='INSERT' THEN
            IF NEW.status<>'DRAFT' THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a supplier payment is created as a draft';
            END IF;
            RETURN NEW;
          END IF;
          IF (to_jsonb(NEW)-lifecycle) <> (to_jsonb(OLD)-lifecycle) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment facts are immutable';
          END IF;
          IF OLD.approved_by IS NOT NULL AND (
               NEW.approved_by IS DISTINCT FROM OLD.approved_by
            OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
            OR NEW.approval_reference IS DISTINCT FROM OLD.approval_reference) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment approval evidence is immutable';
          END IF;
          IF OLD.recorded_by IS NOT NULL AND (
               NEW.recorded_by IS DISTINCT FROM OLD.recorded_by
            OR NEW.recorded_at IS DISTINCT FROM OLD.recorded_at
            OR NEW.bank_reference IS DISTINCT FROM OLD.bank_reference) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment recording evidence is immutable';
          END IF;
          IF NOT ((OLD.status='DRAFT' AND NEW.status IN ('APPROVED','CANCELLED'))
               OR (OLD.status='APPROVED' AND NEW.status IN ('RECORDED','CANCELLED'))
               OR (OLD.status='RECORDED' AND NEW.status='REVERSED')) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid supplier payment transition';
          END IF;
          RETURN NEW;
        END; $$;
"""

_AFTER = """
        CREATE OR REPLACE FUNCTION mod_payables.protect_supplier_payment()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE lifecycle text[] := ARRAY['status','approval_reference','approved_by',
          'approved_at','bank_reference','recorded_by','recorded_at','cancelled_by',
          'cancelled_at','cancel_reason','updated_at','reversed_by','reversed_at',
          'reversal_reason','reversal_date'];
        BEGIN
          IF TG_OP='DELETE' THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payments are never deleted';
          END IF;
          IF TG_OP='INSERT' THEN
            IF NEW.status<>'DRAFT' THEN
              RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='a supplier payment is created as a draft';
            END IF;
            RETURN NEW;
          END IF;
          IF OLD.status='DRAFT' AND NEW.status='APPROVED' THEN
            lifecycle := lifecycle || ARRAY['supplier_bank_account_id',
              'supplier_bank_number_changed_at'];
          ELSIF OLD.status='APPROVED' AND NEW.status='RECORDED' THEN
            lifecycle := lifecycle || ARRAY['value_date','cash_account_ref',
              'reference_key'];
          END IF;
          IF (to_jsonb(NEW)-lifecycle) <> (to_jsonb(OLD)-lifecycle) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment facts are immutable';
          END IF;
          IF OLD.approved_by IS NOT NULL AND (
               NEW.approved_by IS DISTINCT FROM OLD.approved_by
            OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
            OR NEW.approval_reference IS DISTINCT FROM OLD.approval_reference) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment approval evidence is immutable';
          END IF;
          IF OLD.recorded_by IS NOT NULL AND (
               NEW.recorded_by IS DISTINCT FROM OLD.recorded_by
            OR NEW.recorded_at IS DISTINCT FROM OLD.recorded_at
            OR NEW.bank_reference IS DISTINCT FROM OLD.bank_reference) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='supplier payment recording evidence is immutable';
          END IF;
          IF NOT ((OLD.status='DRAFT' AND NEW.status IN ('APPROVED','CANCELLED'))
               OR (OLD.status='APPROVED' AND NEW.status IN ('RECORDED','CANCELLED'))
               OR (OLD.status='RECORDED' AND NEW.status='REVERSED')) THEN
            RAISE EXCEPTION USING ERRCODE='integrity_constraint_violation', MESSAGE='invalid supplier payment transition';
          END IF;
          RETURN NEW;
        END; $$;
"""


def upgrade() -> None:
    op.execute(_AFTER)


def downgrade() -> None:
    op.execute(_BEFORE)
