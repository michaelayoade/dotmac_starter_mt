"""A billing account can be closed: a day and why. While closed it takes no new
charge and no new invoice; money received and credit notes are still recorded.

Revision ID: bi_0040_account_closing
Revises: bi_0039_approval_asks
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0040_account_closing"
down_revision = "bi_0039_approval_asks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_GUARD = f"{_SCHEMA}.refuse_on_a_closed_account"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    table = "billing_accounts"
    op.add_column(table, sa.Column("closed_on", sa.Date()), schema=_SCHEMA)
    op.add_column(table, sa.Column("closed_reason", sa.String(500)), schema=_SCHEMA)
    op.create_check_constraint(
        "ck_billing_accounts_closed",
        table,
        "(closed_on IS NULL) = (closed_reason IS NULL)",
        schema=_SCHEMA,
    )
    op.execute(
        f"GRANT UPDATE (closed_on, closed_reason) ON {_SCHEMA}.{table} TO app_user;"
    )
    # the account row is shared-locked, so a closing and a new charge or invoice
    # take their turn
    op.execute(f"""
        CREATE FUNCTION {_GUARD}() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        DECLARE shut date;
        BEGIN
          SELECT a.closed_on INTO shut FROM {_SCHEMA}.{table} a
            WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.billing_account_id
            FOR SHARE;
          IF shut IS NOT NULL THEN
            RAISE EXCEPTION 'the billing account is closed' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER rated_obligations_account_open
          BEFORE INSERT ON {_SCHEMA}.rated_obligations
          FOR EACH ROW EXECUTE FUNCTION {_GUARD}();
        CREATE TRIGGER documents_account_open_new
          BEFORE INSERT ON {_SCHEMA}.documents
          FOR EACH ROW WHEN (NEW.document_kind = 'invoice')
          EXECUTE FUNCTION {_GUARD}();
        CREATE TRIGGER documents_account_open_issue
          BEFORE UPDATE OF lifecycle ON {_SCHEMA}.documents
          FOR EACH ROW WHEN (NEW.document_kind = 'invoice'
            AND OLD.lifecycle = 'draft' AND NEW.lifecycle = 'issued')
          EXECUTE FUNCTION {_GUARD}();
    """)


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {_SCHEMA}.billing_accounts
                     WHERE closed_on IS NOT NULL)
          THEN RAISE EXCEPTION 'cannot downgrade: accounts are closed'; END IF;
        END $$;
        DROP TRIGGER rated_obligations_account_open
          ON {_SCHEMA}.rated_obligations;
        DROP TRIGGER documents_account_open_new ON {_SCHEMA}.documents;
        DROP TRIGGER documents_account_open_issue ON {_SCHEMA}.documents;
        DROP FUNCTION {_GUARD}();
    """)
    op.drop_constraint("ck_billing_accounts_closed", "billing_accounts", schema=_SCHEMA)
    op.drop_column("billing_accounts", "closed_reason", schema=_SCHEMA)
    op.drop_column("billing_accounts", "closed_on", schema=_SCHEMA)
