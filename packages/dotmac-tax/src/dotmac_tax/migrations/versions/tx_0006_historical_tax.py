"""Append-only evidence tables for tax rows and filings of an earlier system.

Revision ID: tx_0006_historical_tax
Revises: tx_0005_tax_dependencies

The two tables hold what an earlier system recorded, unchanged, so that a later
release can read it. Nothing here posts to a ledger, touches a live tax
position or links to a journal table. The tenant application role can only
SELECT; rows enter through the migration/import role (BYPASSRLS owner). Every
UPDATE, DELETE and TRUNCATE is refused for every role, the owner included, by
`protect_tax_evidence` (row triggers for the first two, a statement trigger for
TRUNCATE).
Each statement is written out in full, with no loop or f-string, so the
architecture test that matches literal text can read it.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tx_0006_historical_tax"
down_revision = "tx_0005_tax_dependencies"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    bind = op.get_bind()
    caller_timeout = bind.execute(
        sa.text("SELECT current_setting('lock_timeout')")
    ).scalar_one()
    # Referencing the policy tables takes a short lock on them.
    op.execute("""
        DO $$ BEGIN
            PERFORM set_config('lock_timeout', '5s', true);
            LOCK TABLE mod_tax.tax_jurisdictions, mod_tax.tax_codes
                IN SHARE ROW EXCLUSIVE MODE;
        END; $$;
    """)

    op.create_table(
        "historical_tax_transactions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("source_system", sa.String(80), nullable=False),
        sa.Column("source_record_id", sa.String(120), nullable=False),
        sa.Column("jurisdiction_id", sa.Uuid(), nullable=False),
        sa.Column("tax_code_id", sa.Uuid(), nullable=False),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("direction", sa.String(24), nullable=False),
        sa.Column("recognition_basis_code", sa.String(100), nullable=False),
        sa.Column("source_type_label", sa.String(80), nullable=False),
        sa.Column("document_kind", sa.String(80), nullable=False),
        sa.Column("document_ref", sa.String(240), nullable=False),
        sa.Column("document_line_ref", sa.String(240), nullable=True),
        sa.Column("document_number", sa.String(120), nullable=True),
        sa.Column("journal_ref", sa.String(240), nullable=True),
        sa.Column("counterparty_kind", sa.String(80), nullable=True),
        sa.Column("counterparty_ref", sa.String(240), nullable=True),
        sa.Column("counterparty_name", sa.String(240), nullable=True),
        sa.Column("counterparty_tax_number", sa.String(80), nullable=True),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("base_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("tax_rate", sa.Numeric(12, 8), nullable=False),
        sa.Column("tax_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("recoverable_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("non_recoverable_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("exchange_rate", sa.Numeric(20, 10), nullable=True),
        sa.Column("reporting_currency_code", sa.String(3), nullable=False),
        sa.Column("reporting_base_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("reporting_tax_amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("source_period_ref", sa.String(240), nullable=True),
        sa.Column("source_return_ref", sa.String(240), nullable=True),
        sa.Column("source_return_box", sa.String(80), nullable=True),
        sa.Column("source_marked_reported", sa.Boolean(), nullable=True),
        sa.Column("source_recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_historical_tax_transactions_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            ["mod_tax.tax_jurisdictions.tenant_id", "mod_tax.tax_jurisdictions.id"],
            ondelete="RESTRICT",
            name="fk_historical_tax_transactions_jurisdiction",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            ["mod_tax.tax_codes.tenant_id", "mod_tax.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_historical_tax_transactions_code",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_historical_tax_transactions_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_record_id",
            name="uq_historical_tax_transactions_source",
        ),
        sa.CheckConstraint(
            "direction IN ('output','input','withholding_payable',"
            "'withholding_receivable','other_evidence')",
            name="ck_historical_tax_transactions_direction",
        ),
        sa.CheckConstraint(
            "btrim(source_system) <> '' AND btrim(source_record_id) <> '' "
            "AND btrim(recognition_basis_code) <> '' "
            "AND btrim(source_type_label) <> '' "
            "AND btrim(document_kind) <> '' AND btrim(document_ref) <> ''",
            name="ck_historical_tax_transactions_text",
        ),
        sa.CheckConstraint(
            "currency_code ~ '^[A-Z]{3}$' AND reporting_currency_code ~ '^[A-Z]{3}$'",
            name="ck_historical_tax_transactions_currency",
        ),
        sa.CheckConstraint(
            "exchange_rate IS NULL OR exchange_rate > 0",
            name="ck_historical_tax_transactions_exchange_rate",
        ),
        schema="mod_tax",
    )
    op.create_index(
        "ix_historical_tax_transactions_jurisdiction_date",
        "historical_tax_transactions",
        ["tenant_id", "jurisdiction_id", "occurred_on"],
        schema="mod_tax",
    )
    op.create_index(
        "ix_historical_tax_transactions_code_date",
        "historical_tax_transactions",
        ["tenant_id", "tax_code_id", "occurred_on"],
        schema="mod_tax",
    )
    op.create_index(
        "ix_historical_tax_transactions_document",
        "historical_tax_transactions",
        ["tenant_id", "document_kind", "document_ref"],
        schema="mod_tax",
    )

    op.create_table(
        "historical_tax_filings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("source_system", sa.String(80), nullable=False),
        sa.Column("source_record_id", sa.String(120), nullable=False),
        sa.Column("source_period_ref", sa.String(240), nullable=True),
        sa.Column("source_return_ref", sa.String(240), nullable=True),
        sa.Column("jurisdiction_id", sa.Uuid(), nullable=False),
        sa.Column("period_label", sa.String(120), nullable=False),
        sa.Column("frequency_code", sa.String(40), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("extended_due_on", sa.Date(), nullable=True),
        sa.Column("return_kind_code", sa.String(100), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("source_state_label", sa.String(80), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("output_tax", sa.Numeric(20, 6), nullable=True),
        sa.Column("input_tax", sa.Numeric(20, 6), nullable=True),
        sa.Column("net_tax", sa.Numeric(20, 6), nullable=True),
        sa.Column("adjustment", sa.Numeric(20, 6), nullable=True),
        sa.Column("final_amount", sa.Numeric(20, 6), nullable=True),
        sa.Column("box_values", sa.JSON(), nullable=True),
        sa.Column("filed_on", sa.Date(), nullable=True),
        sa.Column("filed_by_ref", sa.String(240), nullable=True),
        sa.Column("filing_reference", sa.String(240), nullable=True),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("payment_reference", sa.String(240), nullable=True),
        sa.Column("payment_journal_ref", sa.String(240), nullable=True),
        sa.Column("amends_filing_id", sa.Uuid(), nullable=True),
        sa.Column("amendment_reason", sa.String(500), nullable=True),
        sa.Column("source_recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "imported_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_historical_tax_filings_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "jurisdiction_id"],
            ["mod_tax.tax_jurisdictions.tenant_id", "mod_tax.tax_jurisdictions.id"],
            ondelete="RESTRICT",
            name="fk_historical_tax_filings_jurisdiction",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "amends_filing_id"],
            [
                "mod_tax.historical_tax_filings.tenant_id",
                "mod_tax.historical_tax_filings.id",
            ],
            ondelete="RESTRICT",
            name="fk_historical_tax_filings_amends",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_historical_tax_filings_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_record_id",
            name="uq_historical_tax_filings_source",
        ),
        sa.CheckConstraint(
            "period_end >= period_start", name="ck_historical_tax_filings_period"
        ),
        sa.CheckConstraint(
            "state IN ('open','filed','closed')",
            name="ck_historical_tax_filings_state",
        ),
        sa.CheckConstraint(
            "return_kind_code = '' OR return_kind_code ~ '^[a-z0-9]+(_[a-z0-9]+)*$'",
            name="ck_historical_tax_filings_return_kind",
        ),
        sa.CheckConstraint(
            "(currency_code IS NULL AND output_tax IS NULL AND input_tax IS NULL "
            "AND net_tax IS NULL AND adjustment IS NULL AND final_amount IS NULL "
            "AND box_values IS NULL) "
            "OR (return_kind_code <> '' AND currency_code ~ '^[A-Z]{3}$' "
            "AND output_tax IS NOT NULL AND input_tax IS NOT NULL "
            "AND net_tax IS NOT NULL AND adjustment IS NOT NULL "
            "AND final_amount IS NOT NULL)",
            name="ck_historical_tax_filings_totals",
        ),
        sa.CheckConstraint(
            "box_values IS NULL OR json_typeof(box_values) = 'object'",
            name="ck_historical_tax_filings_box_values",
        ),
        sa.CheckConstraint(
            "amends_filing_id IS NULL OR amends_filing_id <> id",
            name="ck_historical_tax_filings_not_self_amending",
        ),
        sa.CheckConstraint(
            "btrim(source_system) <> '' AND btrim(source_record_id) <> '' "
            "AND btrim(period_label) <> '' AND btrim(frequency_code) <> '' "
            "AND btrim(source_state_label) <> ''",
            name="ck_historical_tax_filings_text",
        ),
        schema="mod_tax",
    )
    op.create_index(
        "ix_historical_tax_filings_period",
        "historical_tax_filings",
        ["tenant_id", "jurisdiction_id", "period_start", "period_end"],
        schema="mod_tax",
    )

    op.execute("""
        ALTER TABLE mod_tax.historical_tax_transactions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.historical_tax_transactions FORCE ROW LEVEL SECURITY;
        CREATE POLICY historical_tax_transactions_tenant_isolation ON mod_tax.historical_tax_transactions USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON mod_tax.historical_tax_transactions FROM app_user;
        GRANT SELECT ON mod_tax.historical_tax_transactions TO app_user;
        CREATE TRIGGER protect_tax_evidence BEFORE UPDATE OR DELETE ON mod_tax.historical_tax_transactions FOR EACH ROW EXECUTE FUNCTION mod_tax.protect_tax_evidence();
        CREATE TRIGGER protect_tax_evidence_truncate BEFORE TRUNCATE ON mod_tax.historical_tax_transactions FOR EACH STATEMENT EXECUTE FUNCTION mod_tax.protect_tax_evidence();
        ALTER TABLE mod_tax.historical_tax_filings ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.historical_tax_filings FORCE ROW LEVEL SECURITY;
        CREATE POLICY historical_tax_filings_tenant_isolation ON mod_tax.historical_tax_filings USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON mod_tax.historical_tax_filings FROM app_user;
        GRANT SELECT ON mod_tax.historical_tax_filings TO app_user;
        CREATE TRIGGER protect_tax_evidence BEFORE UPDATE OR DELETE ON mod_tax.historical_tax_filings FOR EACH ROW EXECUTE FUNCTION mod_tax.protect_tax_evidence();
        CREATE TRIGGER protect_tax_evidence_truncate BEFORE TRUNCATE ON mod_tax.historical_tax_filings FOR EACH STATEMENT EXECUTE FUNCTION mod_tax.protect_tax_evidence();
    """)

    bind.execute(
        sa.text("SELECT set_config('lock_timeout', :previous, true)"),
        {"previous": caller_timeout},
    )


def downgrade() -> None:
    # Dropping populated evidence would silently destroy the only copy of the
    # earlier system's tax record. Lock first, look second: an import that is
    # still open must finish (and be seen) before the decision, and the limit
    # holds until both drops are done. Dropping the tables takes exclusive locks
    # on the tables they reference, so those are taken here, in one statement.
    bind = op.get_bind()
    caller_timeout = bind.execute(
        sa.text("SELECT current_setting('lock_timeout')")
    ).scalar_one()
    caller_row_security = bind.execute(
        sa.text("SELECT current_setting('row_security')")
    ).scalar_one()
    op.execute("""
        DO $$
        BEGIN
            PERFORM set_config('lock_timeout', '5s', true);
            LOCK TABLE mod_tax.historical_tax_transactions,
                mod_tax.historical_tax_filings, mod_tax.tax_codes,
                mod_tax.tax_jurisdictions, public.tenants
                IN ACCESS EXCLUSIVE MODE;
            PERFORM set_config('row_security', 'off', true);
            IF EXISTS (SELECT 1 FROM mod_tax.historical_tax_transactions)
                OR EXISTS (SELECT 1 FROM mod_tax.historical_tax_filings) THEN
                RAISE EXCEPTION 'cannot downgrade tax history with historical rows';
            END IF;
        END; $$;
    """)
    op.drop_table("historical_tax_filings", schema="mod_tax")
    op.drop_table("historical_tax_transactions", schema="mod_tax")
    bind.execute(
        sa.text("SELECT set_config('lock_timeout', :previous, true)"),
        {"previous": caller_timeout},
    )
    bind.execute(
        sa.text("SELECT set_config('row_security', :previous, true)"),
        {"previous": caller_row_security},
    )
