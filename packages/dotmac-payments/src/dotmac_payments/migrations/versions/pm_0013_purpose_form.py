"""A payment's purpose is a word a module contributes, so the table checks its
form, not a list, and never lets it change.

Revision ID: pm_0013_purpose_form
Revises: pm_0014_reference_expired
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0013_purpose_form"
down_revision = "pm_0014_reference_expired"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_intents"
_OLD = (
    "'INVOICE_SETTLEMENT', 'ACCOUNT_CREDIT_DEPOSIT', 'SERVICE_FEE', 'PURCHASE_FUNDING'"
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint("ck_payment_intents_purpose", _TABLE, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_payment_intents_purpose",
        _TABLE,
        "purpose ~ '^[A-Z][A-Z0-9_]{2,29}$'",
        schema=_SCHEMA,
    )
    op.execute("""
        CREATE FUNCTION mod_payments.refuse_purpose_change()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog AS $$
        BEGIN
            RAISE EXCEPTION 'the purpose of a payment never changes'
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
    """)
    op.execute(
        "CREATE TRIGGER payment_intents_purpose_fixed "
        "AFTER UPDATE ON mod_payments.payment_intents FOR EACH ROW "
        "WHEN (OLD.purpose IS DISTINCT FROM NEW.purpose) "
        "EXECUTE FUNCTION mod_payments.refuse_purpose_change()"
    )


def downgrade() -> None:
    # forced row security must never hide a row from this decision
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE mod_payments.payment_intents IN ACCESS EXCLUSIVE MODE")
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM mod_payments.payment_intents "
                f"WHERE purpose NOT IN ({_OLD}) LIMIT 1"  # noqa: S608 - literals
            )
        )
        .first()
        is not None
    ):
        raise RuntimeError(
            "cannot downgrade Payments while a newer kind of payment exists"
        )
    op.execute(
        "DROP TRIGGER payment_intents_purpose_fixed ON mod_payments.payment_intents"
    )
    op.execute("DROP FUNCTION mod_payments.refuse_purpose_change()")
    op.drop_constraint("ck_payment_intents_purpose", _TABLE, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_payment_intents_purpose", _TABLE, f"purpose IN ({_OLD})", schema=_SCHEMA
    )
