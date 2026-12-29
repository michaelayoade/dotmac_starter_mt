"""Structural contract for the tenant payables owner."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER, PAYABLES_MIGRATION_OWNER
from dotmac_kernel.record_secrets import Secret
from dotmac_payables import models, records, service
from dotmac_payables.manifest import module

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/pa_0001_payables.py"
SEVENTH_MIGRATION = ROOT / "migrations/versions/pa_0007_separation_policy.py"
SIXTH_MIGRATION = ROOT / "migrations/versions/pa_0006_tax_release_hist_credit.py"
FIFTH_MIGRATION = ROOT / "migrations/versions/pa_0005_reversal_settled_history.py"
FOURTH_MIGRATION = ROOT / "migrations/versions/pa_0004_supplier_payments.py"
# Tables created by a later revision carry their own RLS/immutability tests.
_LATER_MIGRATION_TABLES = {
    "supplier_offers",
    "supplier_shares",
    "historical_invoice_receipts",
    "supplier_payments",
    "supplier_payment_allocations",
    "supplier_payment_withholdings",
    "invoice_recognitions",
    "historical_settlements",
    "tax_deferral_policies",
    "supplier_payment_tax_releases",
    "historical_tax_deferrals",
    "historical_credit_receipts",
    "historical_credit_settlements",
    "credit_note_tax_splits",
    "credit_application_tax_releases",
    "supplier_advance_tax_releases",
    "supplier_bank_accounts",
    "supplier_bills",
    "supplier_bill_lines",
    "supplier_advances",
    "supplier_advance_uses",
    "supplier_payment_sheets",
    "supplier_payment_sheet_lines",
    "supplier_visits",
    "supplier_visit_bills",
    "contractor_money",
    "contractor_work",
    "contractor_work_shares",
    "contractor_received",
    "contractor_unknown",
    "contractor_answer_shares",
    "contractor_former_recipients",
}
SECOND_MIGRATION = ROOT / "migrations/versions/pa_0002_optional_supplier_doc.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_manifest_matches_same_change_namespace_allocation() -> None:
    assert PAYABLES_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.code == PAYABLES_MIGRATION_OWNER.owner == "payables"
    assert module.short_code == "payables"
    assert module.migration_prefix == "pa"
    assert module.migration_branch == "payables"
    assert module.db_schema == "mod_payables"
    assert tuple(module.platform_tables) == ()


def test_every_table_is_tenant_scoped_and_internal_fks_are_composite() -> None:
    assert set(module.tables) == set(models.TABLES)
    for model in models.ALL_MODELS:
        table = model.__table__
        assert table.schema == "mod_payables"
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques, table.name
        for constraint in table.foreign_key_constraints:
            targets = tuple(e.target_fullname for e in constraint.elements)
            if not any(target.startswith("mod_payables.") for target in targets):
                continue
            assert next(column.name for column in constraint.columns) == "tenant_id"
            assert targets[0].endswith(".tenant_id")


def test_payables_contains_no_payment_execution_or_cross_domain_foreign_keys() -> None:
    forbidden_columns = {
        "supplier_id",
        "purchase_order_id",
        "goods_receipt_id",
        "journal_entry_id",
        "bank_account_id",
        "payment_batch_id",
        "provider_id",
        "credential_id",
    }
    for model in models.ALL_MODELS:
        assert not (forbidden_columns & set(model.__table__.c.keys()))

    combined = "\n".join(
        path.read_text(encoding="utf-8") for path in ROOT.rglob("*.py")
    )
    assert "dotmac_accounting" not in combined
    assert "httpx" not in combined
    assert "requests" not in combined
    # Payables pays nothing itself and holds no company bank account: the only
    # accounts it knows are its suppliers'.
    assert not re.findall(r"(?<!supplier_)bank_account", combined)
    number = records.SupplierBankAccount.__table__.c.number_secret_sealed
    assert isinstance(number.type, Secret)
    assert "payables.supplier_bank_account.show" in str(number.info)


@pytest.mark.parametrize(
    ("package", "link"),
    [("dotmac_banking", "bank_link.py"), ("dotmac_tax", "tax_link.py")],
)
def test_banking_and_tax_are_named_in_their_link_only(package: str, link: str) -> None:
    """Every other file asks through the contract, and each link takes only what
    the other module publishes."""
    names = {
        path.name: re.findall(
            rf"^\s*(?:from|import) ({package}[\w.]*)",
            path.read_text(encoding="utf-8"),
            re.M,
        )
        for path in ROOT.rglob("*.py")
    }
    assert {name: found for name, found in names.items() if found} == {link: [package]}


def test_service_owns_no_session_or_transaction() -> None:
    tree = ast.parse(Path(inspect.getfile(service)).read_text(encoding="utf-8"))
    calls = {
        getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert not ({"commit", "rollback", "SessionLocal", "sessionmaker"} & calls)


def test_migration_proves_rls_and_immutable_observations() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    for table in set(module.tables) - _LATER_MIGRATION_TABLES:
        qualified = f"mod_payables.{table}"
        assert f"{qualified} ENABLE ROW LEVEL SECURITY" in source
        assert f"{qualified} FORCE ROW LEVEL SECURITY" in source
        assert f"CREATE POLICY {table}_tenant_isolation" in source
    assert "protect_immutable_payables_evidence" in source
    for table in (
        "liability_events",
        "credit_applications",
        "settlement_observations",
        "accounting_receipts",
    ):
        assert f"{table}_immutable" in source


def test_supplier_document_number_is_optional_in_model_and_migration() -> None:
    assert models.SupplierInvoice.__table__.c.supplier_document_number.nullable is True
    assert models.CreditNote.__table__.c.supplier_document_number.nullable is True

    source = SECOND_MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "pa_0001_payables"' in source
    for table in ("supplier_invoices", "credit_notes"):
        assert f'"{table}"' in source
    assert '_TABLES = ("supplier_invoices", "credit_notes")' in source
    assert "for table in _TABLES" in source
    assert "for table in reversed(_TABLES)" in source
    assert source.count('"supplier_document_number"') >= 2
    assert source.count("nullable=True") == 1
    assert source.count("nullable=False") == 1


def test_payables_lineage_loads_as_one_alembic_head() -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(ROOT / "migrations"))
    scripts = ScriptDirectory.from_config(config)

    assert scripts.get_heads() == ["pa_0036_reference_once"]
    assert scripts.get_bases() == ["pa_0001_payables"]


def test_lineage_passes_the_composed_migration_gate() -> None:
    from dotmac_kernel.migrations.gate import run_gate

    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

    report = run_gate(
        [module],
        [
            REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
            REPO_ROOT / "alembic/versions",
            MIGRATION.parent,
        ],
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
    )
    assert report.ok, report.violations


def test_historical_receipt_is_forward_only_and_immutable() -> None:
    source = (MIGRATION.parent / "pa_0003_historical_invoice.py").read_text()
    assert 'down_revision = "pa_0002_optional_supplier_doc"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "historical_invoice_receipts_immutable" in source
    assert "GRANT SELECT, INSERT" in source
    table = models.HistoricalInvoiceReceipt.__table__
    assert len(table.foreign_key_constraints) == 4


def test_supplier_payment_migration_is_additive_forward_only_and_tenant_safe() -> None:
    source = FOURTH_MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "pa_0003_historical_invoice"' in source
    for table in (
        "supplier_payments",
        "supplier_payment_allocations",
        "supplier_payment_withholdings",
    ):
        assert f"{table}_tenant_isolation" in source or "_tenant_isolation" in source
        assert table in module.tables
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "protect_supplier_payment()" in source
    assert "supplier_payments_lifecycle" in source
    assert "_append_only" in source
    # Additive only: never alters or drops a released table or column.
    assert "op.add_column" not in source
    assert "op.alter_column" not in source
    assert "op.drop_column" not in source
    assert "ALTER TABLE mod_payables.supplier_invoices" not in source
    # Same downgrade policy as pa_0003: refuse once evidence exists.
    assert "supplier payments require forward correction" in source
    fks = {
        models.SupplierPayment: 1,
        models.SupplierPaymentAllocation: 3,
        models.SupplierPaymentWithholding: 2,
    }
    for model, count in fks.items():
        assert len(model.__table__.foreign_key_constraints) == count, model


def test_migration_check_text_matches_the_model() -> None:
    from importlib import import_module

    migration = import_module(
        "dotmac_payables.migrations.versions.pa_0005_reversal_settled_history"
    )
    assert (
        migration.SUPPLIER_PAYMENT_EVIDENCE_CHECK
        == models.SUPPLIER_PAYMENT_EVIDENCE_CHECK
    )
    # a7 (D-9) relaxes the separation predicate per row; the a5 text is the
    # unconditional predicate the a7 text wraps.
    a7 = import_module("dotmac_payables.migrations.versions.pa_0007_separation_policy")
    assert a7.SUPPLIER_PAYMENT_SOD_CHECK == models.SUPPLIER_PAYMENT_SOD_CHECK
    assert models.SUPPLIER_PAYMENT_SOD_CHECK == (
        "NOT separation_enforced OR (" + migration.SUPPLIER_PAYMENT_SOD_CHECK + ")"
    )


def test_a5_migration_is_additive_guarded_and_forward_only() -> None:
    source = FIFTH_MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "pa_0004_supplier_payments"' in source
    for table in ("invoice_recognitions", "historical_settlements"):
        assert f"{table}_tenant_isolation" in source
        assert f"mod_payables.{table} ENABLE ROW LEVEL SECURITY" in source
        assert f"mod_payables.{table} FORCE ROW LEVEL SECURITY" in source
        assert table in module.tables
    assert "invoice_recognitions_guard" in source
    assert "historical_settlements_immutable" in source
    assert (
        "CREATE OR REPLACE FUNCTION mod_payables.protect_supplier_payment()" in source
    )
    assert "RECORDED' AND NEW.status='REVERSED'" in source
    # Additive: no released column is altered or dropped on upgrade.
    upgrade = source.split("def upgrade")[1].split("def downgrade")[0]
    assert "op.alter_column" not in upgrade
    assert "op.drop_column" not in upgrade
    assert "op.drop_table" not in upgrade
    # Downgrade policy: refused once rows exist.
    assert "require forward correction" in source


def test_supplier_payment_commands_never_post_to_accounting_or_move_money() -> None:
    from dotmac_payables import contracts

    assert contracts.SupplierPaymentStatus.RECORDED.value == "RECORDED"
    source = Path(inspect.getfile(service)).read_text(encoding="utf-8")
    for forbidden in ("transfer(", "dotmac_accounting", "post_journal"):
        assert forbidden not in source


def test_a6_migration_is_additive_tenant_safe_and_forward_only() -> None:
    source = SIXTH_MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "pa_0005_reversal_settled_history"' in source
    assert len("pa_0006_tax_release_hist_credit") <= 32  # alembic_version.version_num
    new_tables = (
        "tax_deferral_policies",
        "supplier_payment_tax_releases",
        "historical_tax_deferrals",
        "historical_credit_receipts",
        "historical_credit_settlements",
        "credit_note_tax_splits",
        "credit_application_tax_releases",
    )
    for table in new_tables:
        assert table in module.tables
        assert "FORCE ROW LEVEL SECURITY" in source
        assert f'"{table}"' in source
        assert f"mod_payables.{table})" in source
    assert "_tenant_isolation ON mod_payables.{table}" in source
    # Append-only evidence with SELECT and INSERT grants only.
    assert "GRANT SELECT, INSERT ON mod_payables.{table} TO app_user" in source
    assert "UPDATE, DELETE" not in source
    # Additive: no released table or column is altered or dropped on upgrade.
    upgrade = source.split("def upgrade")[1].split("def downgrade")[0]
    assert "op.alter_column" not in upgrade
    assert "op.drop_column" not in upgrade
    assert "op.drop_table" not in upgrade
    assert "RuntimeError" in source.split("def downgrade")[1]
    # The release rows are the frozen source of every consequence line, so the
    # policy accounts are copied onto the row rather than joined at build time.
    columns = models.SupplierPaymentTaxRelease.__table__.c
    assert {"deferral_account_ref", "release_account_ref", "amount"} <= set(
        columns.keys()
    )


def test_a7_migration_stamps_the_policy_and_forbids_changing_it() -> None:
    source = SEVENTH_MIGRATION.read_text(encoding="utf-8")
    assert 'down_revision = "pa_0006_tax_release_hist_credit"' in source
    assert len("pa_0007_separation_policy") <= 32  # alembic_version.version_num
    assert "separation_enforced" in models.SupplierPayment.__table__.c
    # NOT NULL, column default true: existing rows stay strict.
    assert "nullable=False" in source
    assert "server_default=sa.true()" in source
    # The stamp cannot change once written.
    assert "supplier_payments_guard_policy" in source
    assert "BEFORE UPDATE ON mod_payables.supplier_payments" in source
    # Downgrade refuses while any row was written under the relaxed policy.
    down = source.split("def downgrade")[1]
    assert "WHERE NOT separation_enforced" in down
    assert "RuntimeError" in down


def test_a7_downgrade_locks_the_table_before_the_relaxed_row_check() -> None:
    down = SEVENTH_MIGRATION.read_text(encoding="utf-8").split("def downgrade")[1]
    assert down.index("SHARE ROW EXCLUSIVE MODE") < down.index(
        "WHERE NOT separation_enforced"
    )
