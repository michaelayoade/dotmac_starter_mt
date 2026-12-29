"""An invoice draft can be withdrawn. A withdrawn draft and its lines no longer
change, as an issued one's.

Revision ID: bi_0048_draft_withdrawn
Revises: bi_0050_payment_bank_namings
"""

from __future__ import annotations

# ruff: noqa: S608 - closed identifiers; no input reaches this DDL
import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0048_draft_withdrawn"
down_revision = "bi_0050_payment_bank_namings"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_DRAFTS = "invoice_drafts"
_CHECK = f"ck_{_DRAFTS}_status"


def _guards(fixed: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {_SCHEMA}.refuse_issued_draft() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.status IN ({fixed}) THEN
            RAISE EXCEPTION 'an issued or withdrawn draft does not change';
          END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END $$;
        CREATE OR REPLACE FUNCTION {_SCHEMA}.refuse_issued_draft_line()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          of_draft uuid;
          of_tenant uuid;
        BEGIN
          IF TG_OP = 'INSERT' THEN
            of_draft := NEW.draft_id; of_tenant := NEW.tenant_id;
          ELSE
            of_draft := OLD.draft_id; of_tenant := OLD.tenant_id;
          END IF;
          IF EXISTS (
            SELECT 1 FROM {_SCHEMA}.{_DRAFTS} d
            WHERE d.tenant_id = of_tenant AND d.status IN ({fixed})
              AND (d.id = of_draft OR (TG_OP = 'UPDATE' AND d.id = NEW.draft_id))
          ) THEN
            RAISE EXCEPTION
              'the lines of an issued or withdrawn draft do not change';
          END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END $$;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def _statuses(length: int, allowed: str) -> None:
    op.drop_constraint(_CHECK, _DRAFTS, schema=_SCHEMA)
    op.alter_column(_DRAFTS, "status", type_=sa.String(length), schema=_SCHEMA)
    op.create_check_constraint(
        _CHECK, _DRAFTS, f"status IN ({allowed})", schema=_SCHEMA
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    _statuses(9, "'draft', 'issued', 'withdrawn'")
    _guards("'issued', 'withdrawn'")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {_SCHEMA}.{_DRAFTS} WHERE status = 'withdrawn')
          THEN RAISE EXCEPTION 'cannot downgrade: drafts are withdrawn'; END IF;
        END $$;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    _statuses(6, "'draft', 'issued'")
    _guards("'issued'")
