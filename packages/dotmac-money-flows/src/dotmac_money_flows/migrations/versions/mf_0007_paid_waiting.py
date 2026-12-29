"""A charge that was paid and has no invoice yet.

Revision ID: mf_0007_paid_waiting
Revises: mf_0006_charging_switch

Two columns on the funded charges, filled together or not at all, and the
guard of ``mf_0002`` replaced: from "pending" to "pending" the two may only be
filled or emptied; otherwise they are kept or emptied, and are always kept when
the charge is discharged. A charge that needs a look keeps both.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0007_paid_waiting"
down_revision = "mf_0006_charging_switch"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"
_TABLE = "funded_charge_instances"
_GUARD = f"{_SCHEMA}.guard_funded_charge_instance"

#: As ``mf_0002`` wrote it, with the rules of the two new columns.
_FUNCTION = f"""
CREATE OR REPLACE FUNCTION {_GUARD}()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state NOT IN ('pending', 'discharged', 'attention_required') THEN
            RAISE EXCEPTION
                'funded charge instance may only be inserted as pending, discharged or attention_required'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.version <> 0 THEN
            RAISE EXCEPTION 'funded charge instance must be inserted at version 0'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.paid_from IS NOT NULL OR NEW.hold_id IS NOT NULL THEN
            RAISE EXCEPTION 'funded charge instance is inserted unpaid'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.charge_ref IS DISTINCT FROM OLD.charge_ref
       OR NEW.billing_account_id IS DISTINCT FROM OLD.billing_account_id
       OR NEW.service_ref IS DISTINCT FROM OLD.service_ref
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'funded charge instance identity is immutable'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF (OLD.obligation_id IS NOT NULL
            AND NEW.obligation_id IS DISTINCT FROM OLD.obligation_id)
       OR (OLD.document_id IS NOT NULL
            AND NEW.document_id IS DISTINCT FROM OLD.document_id)
       OR (OLD.credit_draw_id IS NOT NULL
            AND NEW.credit_draw_id IS DISTINCT FROM OLD.credit_draw_id) THEN
        RAISE EXCEPTION
            'funded charge instance discharge references are never changed once set'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.state IN ('discharged', 'withdrawn') THEN
        RAISE EXCEPTION 'funded charge instance in terminal state % is immutable',
            OLD.state USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.state = 'pending' AND NEW.state = 'pending' THEN
        IF (OLD.paid_from IS NULL) = (NEW.paid_from IS NULL)
           OR (NEW.paid_from IS NULL) <> (NEW.hold_id IS NULL)
           OR NEW.reason_code IS DISTINCT FROM OLD.reason_code
           OR NEW.policy_version IS DISTINCT FROM OLD.policy_version
           OR NEW.funding_settlement_id IS DISTINCT FROM OLD.funding_settlement_id
           OR NEW.actor_ref IS DISTINCT FROM OLD.actor_ref THEN
            RAISE EXCEPTION
                'a pending funded charge only becomes paid or stops being paid'
                USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF NOT (
        (OLD.state = 'pending'
            AND NEW.state IN ('discharged', 'attention_required', 'withdrawn'))
        OR (OLD.state = 'attention_required'
            AND NEW.state IN ('attention_required', 'pending', 'discharged', 'withdrawn'))
    ) THEN
        RAISE EXCEPTION 'funded charge instance transition % to % is not allowed',
            OLD.state, NEW.state USING ERRCODE = 'restrict_violation';
    ELSIF NEW.state = 'discharged' AND (
        NEW.paid_from IS DISTINCT FROM OLD.paid_from
        OR NEW.hold_id IS DISTINCT FROM OLD.hold_id
    ) THEN
        RAISE EXCEPTION 'a discharged funded charge keeps what it was paid from'
            USING ERRCODE = 'restrict_violation';
    ELSIF NEW.state <> 'discharged' AND NEW.paid_from IS NOT NULL AND (
        NEW.paid_from IS DISTINCT FROM OLD.paid_from
        OR NEW.hold_id IS DISTINCT FROM OLD.hold_id
    ) THEN
        RAISE EXCEPTION 'what a funded charge was paid from is kept or emptied'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.version <> OLD.version + 1 THEN
        RAISE EXCEPTION 'funded charge instance version must advance by exactly one'
            USING ERRCODE = 'restrict_violation';
    END IF;
    NEW.updated_at := pg_catalog.now();
    RETURN NEW;
END;
$$;
"""


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("paid_from", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("hold_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_check_constraint(
        "ck_funded_charge_instances_paid_both",
        _TABLE,
        "(paid_from IS NULL) = (hold_id IS NULL)",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_funded_charge_instances_paid_states",
        _TABLE,
        "paid_from IS NULL OR state IN ('pending', 'discharged', 'attention_required')",
        schema=_SCHEMA,
    )
    op.execute(_FUNCTION)


def downgrade() -> None:
    raise RuntimeError("the guard of paid charges is not taken away again")
