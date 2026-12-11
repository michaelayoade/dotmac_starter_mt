"""Structural contract for the tenant accounting owner."""

from __future__ import annotations

import ast
import inspect
import tomllib
from pathlib import Path

from dotmac_accounting import models, service
from dotmac_accounting.manifest import module
from dotmac_kernel.namespaces import (
    ACCOUNTING_MIGRATION_OWNER,
    MIGRATION_OWNER_LEDGER,
)

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/ac_0001_accounting.py"
REPO_ROOT = Path(__file__).resolve().parents[2]
DOSSIER = REPO_ROOT / "packages/dotmac-accounting/EXTRACTION.toml"


def _clean_cutover_violations(dossier: dict[str, object]) -> list[str]:
    first_cutover = str(dossier.get("first_cutover", ""))
    evidence = str(dossier.get("shadow_and_drift", ""))
    required_first_cutover = (
        "governed opening state",
        "never replays legacy journal",
        "read-only owner of pre-cutover history",
        "cross-database sealing protocol",
    )
    required_evidence = (
        "independently migrated clean databases",
        "Legacy full-history digests remain forensic evidence",
        "not import or parity targets",
    )
    return [
        f"first_cutover missing {phrase!r}"
        for phrase in required_first_cutover
        if phrase not in first_cutover
    ] + [
        f"shadow_and_drift missing {phrase!r}"
        for phrase in required_evidence
        if phrase not in evidence
    ]


def test_manifest_matches_same_change_namespace_allocation() -> None:
    assert ACCOUNTING_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.code == ACCOUNTING_MIGRATION_OWNER.owner == "accounting"
    assert module.short_code == "accounting"
    assert module.migration_prefix == "ac"
    assert module.migration_branch == "accounting"
    assert module.db_schema == "mod_accounting"
    assert tuple(module.platform_tables) == ()
    assert set(module.requires) == {
        "tenant_scope_catalog.v1",
        "module_database_roles.v1",
        "idempotency_ledger.v1",
    }


def test_every_table_is_tenant_scoped_and_internal_fks_are_composite() -> None:
    assert set(module.tables) == set(models.TABLES)
    for model in models.ALL_MODELS:
        table = model.__table__
        assert table.schema == "mod_accounting"
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques, table.name
        for constraint in table.foreign_key_constraints:
            targets = tuple(e.target_fullname for e in constraint.elements)
            if not any(target.startswith("mod_accounting.") for target in targets):
                continue
            assert next(column.name for column in constraint.columns) == "tenant_id"
            assert targets[0].endswith(".tenant_id")


def test_dimensions_are_open_rows_not_fixed_product_columns() -> None:
    journal_line = models.JournalLine.__table__
    forbidden = {"cost_center_id", "project_id", "segment_id", "business_unit_id"}
    assert not (forbidden & set(journal_line.c.keys()))
    assert models.JournalLineDimension.__table__.c.dimension_value_id.nullable is False
    assert models.PostedLedgerDimension.__table__.c.dimension_code.nullable is False


def test_service_owns_no_session_transaction_or_sibling_module() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(
                    node.func, "attr", None
                )
                assert name not in {
                    "commit",
                    "rollback",
                    "SessionLocal",
                    "sessionmaker",
                }
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name == "app" or name.startswith(("app.", "fastapi")):
                    offenders.append(f"{path.name}: {name}")
                if name.startswith("dotmac_") and not name.startswith(
                    ("dotmac_accounting", "dotmac_kernel")
                ):
                    offenders.append(f"{path.name}: {name}")
    assert not offenders


def test_migration_proves_rls_and_database_immutability() -> None:
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(MIGRATION.parent.glob("ac_*.py"))
    )
    for table in module.tables:
        qualified = f"mod_accounting.{table}"
        assert f"{qualified} ENABLE ROW LEVEL SECURITY" in source
        assert f"{qualified} FORCE ROW LEVEL SECURITY" in source
        assert f"CREATE POLICY {table}_tenant_isolation" in source
    assert "protect_posted_journal" in source
    assert "protect_immutable_accounting_evidence" in source
    assert "posted_ledger_lines_immutable" in source
    assert "posted_ledger_dimensions_immutable" in source
    assert "period_events_immutable" in source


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


def test_erp_first_cutover_forbids_legacy_accounting_history_replay() -> None:
    dossier = tomllib.loads(DOSSIER.read_text(encoding="utf-8"))
    assert not _clean_cutover_violations(dossier)


def test_clean_cutover_dossier_guard_is_sensitive() -> None:
    dossier = tomllib.loads(DOSSIER.read_text(encoding="utf-8"))
    dossier["first_cutover"] = "Copy every legacy journal into the new database."
    dossier["shadow_and_drift"] = "Compare row counts after import."

    violations = _clean_cutover_violations(dossier)

    assert len(violations) == 7
    assert "first_cutover missing 'never replays legacy journal'" in violations
    assert "shadow_and_drift missing 'not import or parity targets'" in violations


def test_account_maintenance_migration_guards_identity_and_history() -> None:
    source = (MIGRATION.parent / "ac_0004_account_maintenance.py").read_text(
        encoding="utf-8"
    )
    assert 'down_revision = "ac_0003_draft_void"' in source
    assert "account identity is immutable" in source
    assert "accounts_maintenance_guard" in source
    assert "account_changes_immutable" in source
    # Append-only history: the application role can read and add, never alter.
    assert "GRANT SELECT, INSERT ON mod_accounting.account_changes" in source
    assert "cannot downgrade ac_0004" in source


def test_posting_intake_migration_is_append_only_and_terminal() -> None:
    source = (MIGRATION.parent / "ac_0005_posting_intake.py").read_text(
        encoding="utf-8"
    )
    assert 'down_revision = "ac_0004_account_maintenance"' in source
    assert "posting intake rows are never deleted" in source
    assert "posting intake terminal state is terminal" in source
    assert "posting intake evidence is immutable" in source
    # The runtime role: INSERT and a column-limited UPDATE, never DELETE.
    assert "GRANT SELECT, INSERT ON mod_accounting.posting_intake_rows" in source
    assert "GRANT UPDATE (" in source
    import re

    assert re.search(r"GRANT[^;]*DELETE", source) is None
    assert "cannot downgrade ac_0005" in source


def test_accounting_names_no_producer_and_imports_no_sibling() -> None:
    src = ROOT
    for name in (
        "posting_contract.py",
        "posting_catalogue.py",
        "posting_settings.py",
        "posting_config.py",
        "posting_conformance.py",
        "posting_engine.py",
        "posting_windows.py",
        "posting_runtime.py",
        "posting_enable.py",
        "posting_health.py",
        "posting_jobs.py",
    ):
        text = (src / name).read_text(encoding="utf-8")
        for sibling in ("dotmac_billing", "dotmac_tax", "dotmac_payables"):
            assert sibling not in text, (name, sibling)


def test_posting_intake_a2_additions_are_append_only_and_guarded() -> None:
    source = (MIGRATION.parent / "ac_0005_posting_intake.py").read_text(
        encoding="utf-8"
    )
    # the exact-negation row posts against the REVERSAL of the identity it names
    assert (
        "original.source_fingerprint=(NEW.payload #>> '{reverses,fingerprint}')"
        in source
    )
    assert "posting opening seal evidence is immutable" in source
    assert "posting intake conflicts are append-only" in source
    assert "GRANT SELECT, INSERT ON mod_accounting.posting_intake_conflicts" in source
    assert "GRANT SELECT, INSERT ON mod_accounting.posting_opening_seals" in source
    import re

    assert (
        re.search(r"GRANT[^;]*(UPDATE|DELETE)[^;]*posting_intake_conflicts", source)
        is None
    )


def test_posting_jobs_never_import_the_runner_package() -> None:
    text = (ROOT / "posting_jobs.py").read_text(encoding="utf-8")
    assert "dotmac_durable_timers" not in text.replace("durable-timers", "")
    assert "JobOutcome" in text  # taken from the run context's own module
