"""Structural canaries for payment intent and confirmation correlation."""

from __future__ import annotations

import ast
import importlib.util
import inspect
from pathlib import Path

from dotmac_kernel.namespaces import (
    MIGRATION_OWNER_LEDGER,
    PAYMENTS_MIGRATION_OWNER,
)
from dotmac_payments import PROVIDER_MONEY_TABLES_OF_PAYMENTS, models, service
from dotmac_payments.manifest import module
from sqlalchemy import text

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/pm_0001_payment_intents.py"
MERCHANT_MIGRATION = ROOT / "migrations/versions/pm_0005_merchant_context.py"
CASH_MIGRATION = ROOT / "migrations/versions/pm_0006_cash_qualification.py"
REFUND_MIGRATION = ROOT / "migrations/versions/pm_0007_refund_outcomes.py"
PAYOUT_MIGRATION = ROOT / "migrations/versions/pm_0008_provider_payouts.py"
REPORT_MIGRATION = ROOT / "migrations/versions/pm_0009_provider_reports.py"
ASK_MIGRATION = ROOT / "migrations/versions/pm_0010_payment_asks.py"
REFERENCE_MIGRATION = ROOT / "migrations/versions/pm_0009_references.py"
SERVICE_TYPE_MIGRATION = ROOT / "migrations/versions/pm_0013_service_types.py"
CHOICE_MIGRATION = ROOT / "migrations/versions/pm_0016_payment_choices.py"
RETURN_MIGRATION = ROOT / "migrations/versions/pm_0021_provider_returns.py"
ACCOUNT_MIGRATION = ROOT / "migrations/versions/pm_0022_one_merchant_account.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_upgrade_that_fills_old_reports_asks_only_for_the_company() -> None:
    """A colon inside a word of the statement is not a parameter: the upgrade
    stopped in every app that had a company (D-2085)."""
    spec = importlib.util.spec_from_file_location("pm_0021", RETURN_MIGRATION)
    assert spec is not None and spec.loader is not None
    step = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(step)
    assert set(text(step._FILL).compile().params) == {"t"}


def test_the_comparison_says_it_reads_the_returns_and_their_reports() -> None:
    assert {
        "mod_payments.provider_returns",
        "mod_payments.provider_report_answers",
        "mod_payments.provider_reports",
    } <= set(PROVIDER_MONEY_TABLES_OF_PAYMENTS)


def test_manifest_and_tenant_plane_are_exact() -> None:
    assert PAYMENTS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert (
        module.code,
        module.short_code,
        module.migration_prefix,
        module.db_schema,
    ) == ("payments", "payments", "pm", "mod_payments")
    assert tuple(module.tables) == (
        "payment_intents",
        "payment_references",
        "payment_service_types",
        "payment_transfer_proofs",
        "payment_confirmations",
        "merchant_contexts",
        "merchant_context_ends",
        "provider_cash_qualifications",
        "refund_instructions",
        "payment_cash_outcomes",
        "provider_payouts",
        "provider_payout_lines",
        "provider_reports",
        "provider_returns",
        "provider_report_answers",
        "provider_accounts",
        "provider_account_answers",
        "provider_payment_ids",
        "payment_asks",
        "payment_choices",
    )
    assert module.platform_tables == ()
    for name in module.tables:
        table = models.metadata_table(name)
        assert table.schema == "mod_payments"
        assert table.c.tenant_id.nullable is False
        unique_columns = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in unique_columns


def test_money_is_exact_and_never_travels_without_its_currency() -> None:
    for name, amounts in (
        ("payment_intents", ("requested_amount", "confirmed_amount")),
        ("payment_transfer_proofs", ("declared_amount",)),
        ("payment_confirmations", ("confirmed_amount",)),
    ):
        table = models.metadata_table(name)
        assert "currency_code" in table.c
        for column in amounts:
            assert type(table.c[column].type).__name__ == "Numeric"
    source = (ROOT / "models.py").read_text(encoding="utf-8")
    assert "Float" not in source


def test_external_reference_uniqueness_has_no_partial_predicate() -> None:
    """The defect this module exists not to repeat.

    Sub's active `external_id` uniqueness required `provider_id IS NOT NULL`,
    which put CRM-origin payments outside it and needed a SECOND partial index
    to stop a concurrent push double-recording cash. A gap class only closes if
    the rule is unconditional, so a predicate here would be the bug returning.
    """
    table = models.metadata_table("payment_confirmations")
    unique_columns = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("tenant_id", "provider_type", "external_reference") in unique_columns
    migration = MIGRATION.read_text(encoding="utf-8")
    assert "postgresql_where" not in migration
    assert "sqlite_where" not in migration


def test_the_module_holds_no_receivable_or_bank_state() -> None:
    columns = set()
    for name in module.tables:
        columns |= set(models.metadata_table(name).c.keys())
    forbidden = {
        "invoice_id",
        "credit_note_id",
        "ledger_entry_id",
        "allocation_id",
        "bank_account_id",
        "collection_account_id",
        "provider_fee",
        "refunded_amount",
        "settlement_id",
        # B5: provider fees and autopay mandates are dropped, not deferred.
        "fee",
        "fee_amount",
        "mandate",
        "mandate_reference",
        "saved_instrument_reference",
    }
    assert not forbidden & columns
    assert not {c for c in columns if "fee" in c or "mandate" in c}


def test_confirmations_are_append_only_at_the_orm() -> None:
    source = (ROOT / "models.py").read_text(encoding="utf-8")
    assert 'event.listens_for(PaymentConfirmation, "before_update")' in source
    assert 'event.listens_for(PaymentConfirmation, "before_delete")' in source
    assert issubclass(models.PaymentConfirmationImmutableError, RuntimeError)


def test_service_is_flush_only_and_sibling_independent() -> None:
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"commit", "rollback"}
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for imported in modules:
                assert imported != "app" and not imported.startswith("app.")
                assert not (
                    imported.startswith("dotmac_")
                    and not imported.startswith(("dotmac_payments", "dotmac_kernel"))
                )


def test_root_migration_is_a_forced_rls_lineage_and_passes_the_gate() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    merchant_source = MERCHANT_MIGRATION.read_text(encoding="utf-8")
    cash_source = CASH_MIGRATION.read_text(encoding="utf-8")
    refund_source = REFUND_MIGRATION.read_text(encoding="utf-8")
    payout_source = PAYOUT_MIGRATION.read_text(encoding="utf-8")
    report_source = REPORT_MIGRATION.read_text(encoding="utf-8")
    assert "FORCE ROW LEVEL SECURITY" in report_source
    creation_sources = {
        "payment_intents": source,
        "payment_references": REFERENCE_MIGRATION.read_text(encoding="utf-8"),
        "payment_service_types": SERVICE_TYPE_MIGRATION.read_text(encoding="utf-8"),
        "payment_transfer_proofs": source,
        "payment_confirmations": source,
        "merchant_contexts": merchant_source,
        "merchant_context_ends": merchant_source,
        "provider_cash_qualifications": cash_source,
        "refund_instructions": refund_source,
        "payment_cash_outcomes": refund_source,
        "provider_payouts": payout_source,
        "provider_payout_lines": payout_source,
        "provider_reports": report_source,
        "payment_asks": ASK_MIGRATION.read_text(encoding="utf-8"),
        "payment_choices": CHOICE_MIGRATION.read_text(encoding="utf-8"),
        "provider_returns": RETURN_MIGRATION.read_text(encoding="utf-8"),
        "provider_report_answers": RETURN_MIGRATION.read_text(encoding="utf-8"),
        "provider_accounts": ACCOUNT_MIGRATION.read_text(encoding="utf-8"),
        "provider_account_answers": ACCOUNT_MIGRATION.read_text(encoding="utf-8"),
        "provider_payment_ids": ACCOUNT_MIGRATION.read_text(encoding="utf-8"),
    }
    assert set(creation_sources) == set(module.tables)
    for table, creation_source in creation_sources.items():
        if table in (
            "provider_cash_qualifications",
            "provider_reports",
            "payment_asks",
        ):
            assert f'_TABLE = "{table}"' in creation_source
            assert (
                "op.create_table(\n        _TABLE," in creation_source
                or f'op.create_table(\n        "{table}"' in creation_source
            )
        else:
            assert f'op.create_table(\n        "{table}"' in creation_source
    assert "for table in _TENANT_TABLES:" in source
    assert "for table in _TABLES:" in merchant_source
    for migration_source in (source, merchant_source):
        assert (
            "ALTER TABLE mod_payments.{table} ENABLE ROW LEVEL SECURITY"
            in migration_source
        )
        assert (
            "ALTER TABLE mod_payments.{table} FORCE ROW LEVEL SECURITY"
            in migration_source
        )
        assert (
            "CREATE POLICY {table}_tenant_isolation ON mod_payments.{table}"
            in migration_source
        )
        assert "mod_payments.{table} TO app_user" in migration_source

    for statement in (
        "ENABLE ROW LEVEL SECURITY",
        "FORCE ROW LEVEL SECURITY",
    ):
        assert "ALTER TABLE {_SCHEMA}.{table} " + statement in payout_source
    assert "GRANT SELECT, INSERT ON {_SCHEMA}.{table} TO app_user" in payout_source

    assert "for table in _TABLES:" in refund_source
    assert "ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY" in refund_source
    assert "ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY" in refund_source
    assert (
        "CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table}" in refund_source
    )
    assert "GRANT SELECT, INSERT ON {_SCHEMA}.{table} TO app_user" in refund_source

    assert '_SCHEMA = "mod_payments"' in cash_source
    assert "ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY" in cash_source
    assert "ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY" in cash_source
    assert (
        "CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE}" in cash_source
    )
    assert "GRANT SELECT, INSERT ON {_SCHEMA}.{_TABLE} TO app_user" in cash_source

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


def test_refund_and_outcome_code_names_no_provider_and_no_fee_or_mandate() -> None:
    """P3/P4 stay provider-neutral: a provider is data, never a literal."""
    providers = ("paystack", "flutterwave", "stripe", "monnify", "remita", "paypal")
    for path in (
        ROOT / "refunds.py",
        ROOT / "migrations/versions/pm_0007_refund_outcomes.py",
    ):
        source = path.read_text(encoding="utf-8").lower()
        for provider in providers:
            assert provider not in source, (path.name, provider)
    contracts = (ROOT / "contracts.py").read_text(encoding="utf-8").lower()
    for command in ("instructrefund", "observecashoutcome"):
        block = contracts.split(f"class {command}", 1)[1].split("\n\n\n", 1)[0]
        assert "fee" not in block.replace("referenc", "") and "mandate" not in block


def test_refund_service_serializes_on_the_intent_row_and_derives_the_reference() -> (
    None
):
    source = (ROOT / "refunds.py").read_text(encoding="utf-8")
    assert "_intent(db, tenant_id, confirmation.intent_id)" in source
    assert "derive_refund_provider_reference(scope, command.request_id)" in source
    migration = (ROOT / "migrations/versions/pm_0007_refund_outcomes.py").read_text(
        encoding="utf-8"
    )
    assert "FOR UPDATE" in migration
    assert "payment-refund-reference-v1" in migration
    assert "READ COMMITTED" in migration
