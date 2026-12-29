"""An account without a customer may have its name corrected and may get a
customer. A customer once set is never changed.

Revision ID: bi_0043_account_holder_change
Revises: bi_0041_account_holder
"""

from __future__ import annotations

from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0043_account_holder_change"
down_revision = "bi_0041_account_holder"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = f"{_SCHEMA}.billing_accounts"
_GUARD = f"{_SCHEMA}.refuse_another_customer"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(
        f"GRANT UPDATE (holder_name, holder_address, customer_id) ON {_TABLE} "
        "TO app_user;"
    )
    op.execute(f"""
        CREATE FUNCTION {_GUARD}() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF OLD.customer_id IS NOT NULL
             AND NEW.customer_id IS DISTINCT FROM OLD.customer_id THEN
            RAISE EXCEPTION 'the account keeps its customer'
              USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER billing_accounts_keep_customer
          BEFORE UPDATE OF customer_id ON {_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_GUARD}();
    """)


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"DROP TRIGGER billing_accounts_keep_customer ON {_TABLE};")
    op.execute(f"DROP FUNCTION {_GUARD}();")
    op.execute(
        f"REVOKE UPDATE (holder_name, holder_address, customer_id) ON {_TABLE} "
        "FROM app_user;"
    )
