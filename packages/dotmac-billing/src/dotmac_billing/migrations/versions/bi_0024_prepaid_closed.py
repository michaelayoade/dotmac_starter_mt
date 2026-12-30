"""A save never leaves a prepaid customer's invoice open.

``documents.closing_rule`` marks the invoices the rule holds for: the database
stamps it on every new document and on a draft as it is posted. Rows from before
this step stay empty and are not touched.

A deferred constraint trigger on the posting groups looks, at commit, at the
invoices that save could have opened (posted, spread taken back or moved,
withholding, goodwill or imported cash reversed, a credit note reversed). One
that is left open while the account is prepaid at the posting's instant refuses
the whole save. An invoice taken over with something open is not looked at.

No amount or existing row changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0024_prepaid_closed"
down_revision = "bi_0023_opening_parse_once"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"


def _planes() -> list[tuple[str, bool]]:
    """(table prefix, has a tenant column) for each selected plane."""
    selected = selected_module_planes("billing")
    out: list[tuple[str, bool]] = []
    if ModulePlane.TENANT in selected:
        out.append(("", True))
    if ModulePlane.PLATFORM in selected:
        out.append(("platform_", False))
    return out


def _functions(prefix: str, tenant: bool) -> str:
    s = _SCHEMA

    def own(alias: str) -> str:
        return f" AND {alias}.tenant_id = NEW.tenant_id" if tenant else ""

    scope_arg = ", NEW.tenant_id" if tenant else ""
    return f"""
    CREATE FUNCTION {s}.{prefix}stamp_closing_rule() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
    BEGIN
      IF TG_OP = 'INSERT' OR (OLD.issued_at IS NULL AND NEW.issued_at IS NOT NULL)
      THEN
        NEW.closing_rule := 1;
      ELSE
        NEW.closing_rule := OLD.closing_rule;
      END IF;
      RETURN NEW;
    END $$;

    CREATE TRIGGER {prefix}documents_closing_rule
      BEFORE INSERT OR UPDATE ON {s}.{prefix}documents
      FOR EACH ROW EXECUTE FUNCTION {s}.{prefix}stamp_closing_rule();

    CREATE FUNCTION {s}.{prefix}require_prepaid_closed() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
    DECLARE
      v_contract text;
      v_version bigint;
      doc record;
    BEGIN
      SELECT t.contract_type INTO v_contract
        FROM {s}.{prefix}billing_account_terms_versions t
        WHERE t.billing_account_id = NEW.billing_account_id{own("t")}
          AND t.effective_from <= NEW.occurred_at
        ORDER BY t.effective_from DESC, t.recorded_at DESC, t.id DESC LIMIT 1;
      IF v_contract IS NULL THEN
        SELECT t.contract_type INTO v_contract
          FROM {s}.{prefix}billing_terms_defaults_versions t
          WHERE t.effective_from <= NEW.occurred_at{own("t")}
          ORDER BY t.effective_from DESC, t.recorded_at DESC, t.id DESC LIMIT 1;
      END IF;
      IF v_contract IS DISTINCT FROM 'prepaid' THEN
        RETURN NULL;
      END IF;

      SELECT max(g.source_version) INTO v_version
        FROM {s}.{prefix}posting_groups g
        WHERE g.billing_account_id = NEW.billing_account_id{own("g")};

      FOR doc IN
        SELECT d.id, d.currency, d.minor_units
          FROM {s}.{prefix}documents d
          WHERE d.billing_account_id = NEW.billing_account_id{own("d")}
            AND d.document_kind = 'invoice'
            AND d.issued_at IS NOT NULL
            AND d.closing_rule IS NOT NULL
            AND d.authoring_mode NOT IN ('imported_open_item', 'opening_late_item')
            AND (
              (NEW.group_kind = 'invoice_issued'
                AND NEW.source_ref = 'document:' || d.id::text || '\\:issue')
              OR d.id IN (
                SELECT a.document_id FROM {s}.{prefix}allocation_effects a
                  WHERE a.posting_group_id = NEW.id AND a.amount_delta < 0{own("a")}
                UNION ALL
                SELECT w.document_id FROM {s}.{prefix}withholding_discharges w
                  WHERE w.posting_group_id = NEW.id AND w.amount_delta < 0{own("w")}
                UNION ALL
                SELECT n.document_id FROM {s}.{prefix}non_cash_credit_effects n
                  WHERE n.posting_group_id = NEW.id
                    AND n.availability_delta > 0{own("n")}
                UNION ALL
                SELECT c.document_id FROM {s}.{prefix}opening_cash_effects c
                  WHERE c.posting_group_id = NEW.id
                    AND c.effect_kind = 'application_inverse'{own("c")}
                UNION ALL
                SELECT note.credits_document_id
                  FROM {s}.{prefix}posting_groups o
                  JOIN {s}.{prefix}documents note
                    ON o.source_ref = 'credit_note:' || note.id::text{own("note")}
                  WHERE o.id = NEW.reverses_group_id{own("o")}
              )
            )
      LOOP
        IF {s}.has_{prefix}live_invoice_issuance(
             doc.id, NEW.billing_account_id, doc.currency, doc.minor_units{scope_arg})
           AND {s}.opening_{prefix}invoice_room_at(
             doc.id, NEW.billing_account_id, v_version{scope_arg}) > 0
        THEN
          RAISE EXCEPTION 'a prepaid invoice would be left open'
            USING ERRCODE = 'check_violation',
                  CONSTRAINT = '{prefix}prepaid_invoice_closed';
        END IF;
      END LOOP;
      RETURN NULL;
    END $$;

    CREATE CONSTRAINT TRIGGER {prefix}posting_groups_prepaid_closed
      AFTER INSERT ON {s}.{prefix}posting_groups
      DEFERRABLE INITIALLY DEFERRED
      FOR EACH ROW EXECUTE FUNCTION {s}.{prefix}require_prepaid_closed();
    """


def upgrade() -> None:
    for prefix, tenant in _planes():
        table = f"{prefix}documents"
        # Added empty, then defaulted: existing rows are not rewritten.
        op.add_column(
            table,
            sa.Column("closing_rule", sa.SmallInteger(), nullable=True),
            schema=_SCHEMA,
        )
        op.execute(_functions(prefix, tenant))


def downgrade() -> None:
    for prefix, _ in _planes():
        op.execute(
            f"DROP TRIGGER {prefix}posting_groups_prepaid_closed "
            f"ON {_SCHEMA}.{prefix}posting_groups"
        )
        op.execute(
            f"DROP TRIGGER {prefix}documents_closing_rule "
            f"ON {_SCHEMA}.{prefix}documents"
        )
        op.execute(f"DROP FUNCTION {_SCHEMA}.{prefix}require_prepaid_closed()")
        op.execute(f"DROP FUNCTION {_SCHEMA}.{prefix}stamp_closing_rule()")
        op.drop_column(f"{prefix}documents", "closing_rule", schema=_SCHEMA)
