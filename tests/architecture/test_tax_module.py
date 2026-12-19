"""Static contract for the tenant-only tax owner."""

from __future__ import annotations

import ast
import re
import tomllib
from dataclasses import fields
from pathlib import Path
from typing import get_type_hints

import dotmac_tax
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_tax import contracts, models, service
from dotmac_tax.contracts import (
    TaxAuthorityV1,
    TaxCodeV1,
    TaxDeterminationComponentV1,
    TaxDeterminationLineV1,
    TaxDeterminationSetV1,
    TaxJurisdictionV1,
    TaxRuleBandV1,
    TaxRuleV1,
    TaxSubjectClassificationV1,
)
from dotmac_tax.manifest import module
from dotmac_tax.service import (
    determine_tax_set,
    ensure_tax_authority,
    ensure_tax_code,
    ensure_tax_jurisdiction,
    ensure_tax_rule,
    ensure_tax_subject_classification,
    get_tax_authority,
    get_tax_code,
    get_tax_jurisdiction,
    get_tax_rule,
    get_tax_subject_classification,
)

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages/dotmac-tax"
SOURCE = PACKAGE / "src/dotmac_tax"
MIGRATIONS = tuple(sorted((SOURCE / "migrations/versions").glob("tx_*.py")))


def test_manifest_allocates_one_tenant_only_tax_lineage() -> None:
    assert module.code == "tax"
    assert module.version == "0.1.0a8"
    assert module.short_code == "tax"
    assert module.migration_prefix == "tx"
    assert module.migration_branch == "tax"
    assert module.tables == models.TENANT_TABLES
    assert module.platform_tables == ()
    assert set(module.requires) == {
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
    }
    declared = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"
    ]["poetry"]["version"]
    assert declared == dotmac_tax.__version__ == module.version


def test_tax_publishes_an_orm_free_exact_money_determination_contract() -> None:
    assert get_type_hints(determine_tax_set)["return"] is TaxDeterminationSetV1
    published_contracts = {
        "TaxDeterminationComponentV1",
        "TaxDeterminationLineV1",
        "TaxDeterminationSetV1",
    }
    assert published_contracts <= set(contracts.__all__)
    assert published_contracts <= set(dotmac_tax.__all__)
    assert {field.name for field in fields(TaxDeterminationSetV1)} == {
        "tenant_id",
        "determination_set_id",
        "jurisdiction_id",
        "occurred_on",
        "fact_kind",
        "recognition_basis_code",
        "transaction_side",
        "source_amount",
        "net_amount",
        "tax_amount",
        "gross_amount",
        "source_ref",
        "source_version",
        "source_fingerprint",
        "result_fingerprint",
        "evidence_ref",
        "counterparty_ref",
        "supply_ref",
        "place_ref",
        "determined_at",
        "components",
    }
    assert {field.name for field in fields(TaxDeterminationComponentV1)} == {
        "determination_id",
        "determination_set_id",
        "component_sequence",
        "tax_code_id",
        "rule_id",
        "rule_version",
        "treatment_code",
        "calculation_base_code",
        "inclusive",
        "party_category",
        "supply_category",
        "place_code",
        "party_classification_id",
        "supply_classification_id",
        "place_classification_id",
        "base_amount",
        "tax_amount",
        "recoverable_amount",
        "non_recoverable_amount",
        "lines",
    }
    assert get_type_hints(TaxDeterminationSetV1)["source_amount"].__name__ == "Money"
    assert get_type_hints(TaxDeterminationComponentV1)["tax_amount"].__name__ == (
        "Money"
    )
    assert get_type_hints(TaxDeterminationLineV1)["taxable_amount"].__name__ == (
        "Money"
    )

    contracts_tree = ast.parse(
        (SOURCE / "contracts.py").read_text(encoding="utf-8"),
        filename=str(SOURCE / "contracts.py"),
    )
    imported_roots: set[str] = set()
    for node in ast.walk(contracts_tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".", 1)[0])
    assert imported_roots.isdisjoint({"sqlalchemy", "dotmac_tax"})


def test_tax_publishes_orm_free_policy_reads_and_idempotent_ensure_seams() -> None:
    policy_contracts = {
        "TaxAuthorityV1": TaxAuthorityV1,
        "TaxJurisdictionV1": TaxJurisdictionV1,
        "TaxCodeV1": TaxCodeV1,
        "TaxRuleBandV1": TaxRuleBandV1,
        "TaxRuleV1": TaxRuleV1,
        "TaxSubjectClassificationV1": TaxSubjectClassificationV1,
    }
    assert set(policy_contracts) <= set(contracts.__all__)
    assert set(policy_contracts) <= set(dotmac_tax.__all__)
    for contract in policy_contracts.values():
        assert contract.__dataclass_params__.frozen is True

    assert get_type_hints(get_tax_authority)["return"] is TaxAuthorityV1
    assert get_type_hints(get_tax_jurisdiction)["return"] is TaxJurisdictionV1
    assert get_type_hints(get_tax_code)["return"] is TaxCodeV1
    assert get_type_hints(get_tax_rule)["return"] is TaxRuleV1
    assert (
        get_type_hints(get_tax_subject_classification)["return"]
        is TaxSubjectClassificationV1
    )
    assert get_type_hints(ensure_tax_authority)["return"] is TaxAuthorityV1
    assert get_type_hints(ensure_tax_jurisdiction)["return"] is TaxJurisdictionV1
    assert get_type_hints(ensure_tax_code)["return"] is TaxCodeV1
    assert get_type_hints(ensure_tax_rule)["return"] is TaxRuleV1
    assert (
        get_type_hints(ensure_tax_subject_classification)["return"]
        is TaxSubjectClassificationV1
    )

    public_services = {
        "ensure_tax_authority",
        "ensure_tax_jurisdiction",
        "ensure_tax_code",
        "ensure_tax_rule",
        "ensure_tax_subject_classification",
        "get_tax_authority",
        "get_tax_jurisdiction",
        "get_tax_code",
        "get_tax_rule",
        "get_tax_subject_classification",
    }
    assert public_services <= set(dotmac_tax.__all__)
    assert public_services <= set(service.__all__)


def test_tax_python_range_is_compatible_with_kernel_and_erp_first_adopter() -> None:
    tax_metadata = tomllib.loads(
        (PACKAGE / "pyproject.toml").read_text(encoding="utf-8")
    )
    kernel_metadata = tomllib.loads(
        (ROOT / "packages/dotmac-kernel/pyproject.toml").read_text(encoding="utf-8")
    )

    assert (
        tax_metadata["tool"]["poetry"]["dependencies"]["python"]
        == (kernel_metadata["tool"]["poetry"]["dependencies"]["python"])
    )


def test_every_tax_table_has_direct_tenant_identity() -> None:
    associations = {
        models.TaxRuleDependencyCode: (
            ("tenant_id", "rule_id", "tax_code_id"),
            {"rule_id": "tax_rules", "tax_code_id": "tax_codes"},
        ),
        models.TaxDeterminationPriorSet: (
            ("tenant_id", "determination_set_id", "prior_set_id"),
            {
                "determination_set_id": "tax_determination_sets",
                "prior_set_id": "tax_determination_sets",
            },
        ),
        models.TaxDeterminationDependency: (
            ("tenant_id", "determination_id", "prior_determination_id"),
            {
                "determination_id": "tax_determinations",
                "prior_determination_id": "tax_determinations",
                "prior_set_id": "tax_determination_sets",
                "tax_code_id": "tax_codes",
                "rule_id": "tax_rules",
            },
        ),
    }
    for model in models.TENANT_MODELS:
        columns = model.__table__.columns
        assert "tenant_id" in columns, model.__name__
        assert columns["tenant_id"].nullable is False, model.__name__
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in model.__table__.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        if model in associations:
            primary_key, references = associations[model]
            assert tuple(column.name for column in model.__table__.primary_key) == (
                primary_key
            ), model.__name__
            composite_foreign_keys = {
                (
                    tuple(column.name for column in constraint.columns),
                    tuple(element.target_fullname for element in constraint.elements),
                    constraint.ondelete,
                )
                for constraint in model.__table__.foreign_key_constraints
                if len(constraint.columns) > 1
            }
            assert composite_foreign_keys == {
                (
                    ("tenant_id", column),
                    (f"mod_tax.{table}.tenant_id", f"mod_tax.{table}.id"),
                    "RESTRICT",
                )
                for column, table in references.items()
            }, model.__name__
        else:
            assert ("tenant_id", "id") in uniques, model.__name__


def test_tax_members_rates_calendars_and_boxes_are_data_not_code() -> None:
    source = "\n".join(
        path.read_text(encoding="utf-8") for path in SOURCE.rglob("*.py")
    )
    for forbidden in (
        "class TaxType",
        "VAT =",
        "WITHHOLDING =",
        "PAYE =",
        "seed_nigeria",
        "7.5%",
        "0.075",
        "21st day",
        "FIRS",
        "NRS",
        "LIRS",
    ):
        assert forbidden not in source
    assert "tax_kind_code" in models.TaxCode.__table__.c
    assert "due_on" in models.TaxFilingObligation.__table__.c
    assert "box_code" in models.StatutoryReportBox.__table__.c


def test_tax_set_and_classification_models_keep_custom_taxes_composable() -> None:
    assert "tax_code_id" in models.TaxSubjectClassification.__table__.c
    assert "subject_kind" in models.TaxSubjectClassification.__table__.c
    assert "treatment_code" in models.TaxRule.__table__.c
    assert "calculation_sequence" in models.TaxRule.__table__.c
    assert "calculation_base_code" in models.TaxRule.__table__.c
    assert "source_amount" in models.TaxDeterminationSet.__table__.c
    assert "gross_amount" in models.TaxDeterminationSet.__table__.c
    assert "result_seal_state" in models.TaxDeterminationSet.__table__.c
    assert "result_fingerprint" in models.TaxDeterminationSet.__table__.c
    assert "determination_set_id" in models.TaxDetermination.__table__.c


def test_tax_imports_no_product_or_sibling_domain_and_no_gl_foreign_keys() -> None:
    forbidden_roots = {
        "app",
        "dotmac_accounting",
        "dotmac_banking",
        "dotmac_billing",
        "dotmac_payroll",
    }
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert (
                    not {alias.name.split(".", 1)[0] for alias in node.names}
                    & forbidden_roots
                ), path
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".", 1)[0] not in forbidden_roots, path
    for model in models.TENANT_MODELS:
        assert "journal_entry_id" not in model.__table__.c
        assert "fiscal_period_id" not in model.__table__.c


def test_tax_services_are_flush_only() -> None:
    source = (SOURCE / "service.py").read_text(encoding="utf-8")
    for forbidden in (".commit(", ".rollback(", "SessionLocal(", "sessionmaker("):
        assert forbidden not in source


def test_tax_migration_forces_rls_and_protects_filing_evidence() -> None:
    assert [path.name for path in MIGRATIONS] == [
        "tx_0001_tax.py",
        "tx_0002_multi_tax.py",
        "tx_0003_result_fingerprint.py",
        "tx_0004_rule_supersession.py",
        "tx_0005_tax_dependencies.py",
        "tx_0006_historical_tax.py",
    ]
    source = "\n".join(path.read_text(encoding="utf-8") for path in MIGRATIONS)
    compact = re.sub(r"\s+", " ", source)
    assert "protect_tax_evidence" in source
    created_tables: set[str] = set()
    for migration in MIGRATIONS:
        tree = ast.parse(migration.read_text(encoding="utf-8"))
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "op"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                continue
            if node.func.attr == "create_table":
                schema = next(
                    keyword.value
                    for keyword in node.keywords
                    if keyword.arg == "schema"
                )
                schema_name = (
                    constants.get(schema.id)
                    if isinstance(schema, ast.Name)
                    else schema.value
                )
                assert schema_name == module.db_schema
                created_tables.add(node.args[0].value)
            elif node.func.attr == "execute" and isinstance(node.args[0].value, str):
                created_tables.update(
                    re.findall(
                        rf"CREATE TABLE {re.escape(module.db_schema)}\.(\w+)\s*\(",
                        node.args[0].value,
                    )
                )
    assert created_tables == set(module.tables)
    for table in module.tables:
        assert (
            f"ALTER TABLE {module.db_schema}.{table} ENABLE ROW LEVEL SECURITY"
            in compact
        )
        assert (
            f"ALTER TABLE {module.db_schema}.{table} FORCE ROW LEVEL SECURITY"
            in compact
        )
        assert (
            f"CREATE POLICY {table}_tenant_isolation " f"ON {module.db_schema}.{table}"
        ) in compact
    for table in (
        "tax_rules",
        "tax_rule_bands",
        "tax_subject_classifications",
        "tax_determination_sets",
        "tax_determinations",
        "tax_determination_lines",
        "statutory_reports",
        "statutory_report_values",
        "tax_return_events",
        "historical_tax_transactions",
        "historical_tax_filings",
    ):
        assert (
            "CREATE TRIGGER protect_tax_evidence BEFORE UPDATE OR DELETE ON "
            f"{module.db_schema}.{table}"
        ) in compact


def test_tax_result_seal_is_additive_and_does_not_invent_an_a2_backfill() -> None:
    migration = SOURCE / "migrations/versions/tx_0003_result_fingerprint.py"
    source = migration.read_text(encoding="utf-8")
    assert 'down_revision = "tx_0002_multi_tax"' in source
    assert "result_fingerprint" in source
    assert "result_seal_state" in source
    assert "NOT VALID" in source
    assert "preserves those NULL/NULL rows" in source
    assert "UPDATE mod_tax.tax_determination_sets" not in source
    assert "DEFERRABLE INITIALLY DEFERRED" in source
    assert "require_building_tax_result_parent" in source


def test_every_tax_determination_reader_crosses_the_sealed_projector() -> None:
    """Inventory the evidence readers so a new report cannot bypass rv1."""

    evidence_models = {
        "TaxDetermination",
        "TaxDeterminationLine",
        "TaxDeterminationSet",
    }
    importers: dict[Path, set[str]] = {}
    for path in SOURCE.rglob("*.py"):
        source_tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = {
            alias.name
            for node in ast.walk(source_tree)
            if isinstance(node, ast.ImportFrom) and node.module == "dotmac_tax.models"
            for alias in node.names
            if alias.name in evidence_models
        }
        if imported:
            importers[path.relative_to(SOURCE)] = imported
    assert importers == {
        Path("service.py"): evidence_models,
        Path("_dependencies.py"): {"TaxDetermination", "TaxDeterminationSet"},
    }

    tree = ast.parse(
        (SOURCE / "service.py").read_text(encoding="utf-8"),
        filename=str(SOURCE / "service.py"),
    )
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }

    def users(model_name: str) -> set[str]:
        return {
            name
            for name, node in functions.items()
            if any(
                isinstance(child, ast.Name) and child.id == model_name
                for child in ast.walk(node)
            )
        }

    assert users("TaxDetermination") == {
        "_build_tax_policy_result",
        "_determine_tax_set_row",
        "_verified_determination_contracts_for_period",
        "determine_tax",
        "determine_tax_set_v2",
    }
    assert users("TaxDeterminationLine") == {"_build_tax_policy_result"}
    assert users("TaxDeterminationSet") == {
        "_build_tax_policy_result",
        "_determination_set_contract",
        "_determine_tax_set_row",
        "_result_content_fingerprint",
        "_sealed_result_fingerprint",
        "_validate_persisted_result_structure",
        "_verified_determination_contracts_for_period",
        "determine_tax",
        "determine_tax_set_v2",
        "get_tax_determination_set_v2",
    }

    dependency_tree = ast.parse(
        (SOURCE / "_dependencies.py").read_text(encoding="utf-8"),
        filename=str(SOURCE / "_dependencies.py"),
    )
    dependency_functions = {
        node.name: node
        for node in ast.walk(dependency_tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    dependency_users = {
        model_name: {
            name
            for name, node in dependency_functions.items()
            if any(
                isinstance(child, ast.Name) and child.id == model_name
                for child in ast.walk(node)
            )
        }
        for model_name in evidence_models
    }
    assert dependency_users == {
        "TaxDetermination": {"attach_dependency_components"},
        "TaxDeterminationLine": set(),
        "TaxDeterminationSet": {
            "attach_prior_results",
            "resolve_prior_results",
            "result_content_fingerprint_v2",
        },
    }
    prior_reader_names = {
        child.id
        for child in ast.walk(dependency_functions["resolve_prior_results"])
        if isinstance(child, ast.Name)
    }
    assert "_determination_set_contract" in prior_reader_names
    report = functions["generate_statutory_report"]
    report_names = {
        child.id for child in ast.walk(report) if isinstance(child, ast.Name)
    }
    assert {
        *evidence_models,
    }.isdisjoint(report_names)
    assert "_verified_determination_contracts_for_period" in report_names
    verified_reader_names = {
        child.id
        for child in ast.walk(functions["_verified_determination_contracts_for_period"])
        if isinstance(child, ast.Name)
    }
    assert "_determination_set_contract" in verified_reader_names

    preview_names = {
        child.id
        for child in ast.walk(functions["preview_tax_policy"])
        if isinstance(child, ast.Name)
    }
    assert {"_build_tax_policy_result", "TaxPolicyPreviewV1"} <= preview_names
    assert {
        "TaxDeterminationSetV1",
        "_determination_set_contract",
        "_sealed_result_fingerprint",
        "_result_content_fingerprint",
    }.isdisjoint(preview_names)
    for name in ("preview_tax_policy", "_build_tax_policy_result"):
        assert not {
            child.attr
            for child in ast.walk(functions[name])
            if isinstance(child, ast.Attribute)
        } & {"add", "flush", "commit", "rollback"}


HISTORY_TABLES = ("historical_tax_transactions", "historical_tax_filings")
HISTORY_MIGRATION = SOURCE / "migrations/versions/tx_0006_historical_tax.py"


def _history_source() -> tuple[str, str, ast.Module]:
    source = HISTORY_MIGRATION.read_text(encoding="utf-8")
    return source, re.sub(r"\s+", " ", source), ast.parse(source)


def test_history_migration_id_fits_and_follows_the_released_chain() -> None:
    source, _, _ = _history_source()
    assert 'revision = "tx_0006_historical_tax"' in source
    assert len("tx_0006_historical_tax") <= 32
    assert 'down_revision = "tx_0005_tax_dependencies"' in source


def test_history_migration_spells_every_security_statement_in_full() -> None:
    """The literal-text gate must read each statement: no f-string, no loop."""

    _, compact, tree = _history_source()
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)]
    assert not [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.For | ast.While | ast.ListComp | ast.GeneratorExp)
    ]
    for table in HISTORY_TABLES:
        assert f'op.create_table( "{table}",' in compact
        assert f"ALTER TABLE mod_tax.{table} ENABLE ROW LEVEL SECURITY;" in compact
        assert f"ALTER TABLE mod_tax.{table} FORCE ROW LEVEL SECURITY;" in compact
        assert f"CREATE POLICY {table}_tenant_isolation ON mod_tax.{table} " in compact
        assert (
            "CREATE TRIGGER protect_tax_evidence BEFORE UPDATE OR DELETE ON "
            f"mod_tax.{table} FOR EACH ROW EXECUTE FUNCTION "
            "mod_tax.protect_tax_evidence();"
        ) in compact
        # TRUNCATE skips row triggers, so each table needs its own statement trigger.
        assert (
            "CREATE TRIGGER protect_tax_evidence_truncate BEFORE TRUNCATE ON "
            f"mod_tax.{table} FOR EACH STATEMENT EXECUTE FUNCTION "
            "mod_tax.protect_tax_evidence();"
        ) in compact


def test_history_tables_grant_select_only_and_nothing_to_public() -> None:
    _, compact, _ = _history_source()
    grants = re.findall(r"GRANT ([A-Z, ]+) ON (mod_tax\.\w+) TO (\w+)", compact)
    assert sorted(grants) == sorted(
        ("SELECT", f"mod_tax.{table}", "app_user") for table in HISTORY_TABLES
    )
    for table in HISTORY_TABLES:
        # A wider default grant must not survive: revoke, then grant SELECT only.
        revoke = f"REVOKE ALL ON mod_tax.{table} FROM app_user;"
        grant = f"GRANT SELECT ON mod_tax.{table} TO app_user;"
        assert revoke in compact
        assert compact.index(revoke) < compact.index(grant)
    assert "PUBLIC" not in compact
    assert "SECURITY DEFINER" not in compact


def test_history_checks_are_declared_on_the_model_and_match_the_migration() -> None:
    """PostgreSQL-only checks sit on the model with `ddl_if`, same text and names."""

    _, _, tree = _history_source()
    migration_checks: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "CheckConstraint"
        ):
            name = next(k.value.value for k in node.keywords if k.arg == "name")
            migration_checks[name] = node.args[0].value
    model_checks = {
        constraint.name: str(constraint.sqltext)
        for model in (models.HistoricalTaxTransaction, models.HistoricalTaxFiling)
        for constraint in model.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    }
    assert migration_checks == model_checks
    postgres_only = {
        name
        for name, text in migration_checks.items()
        if "~" in text or "btrim" in text or "json_typeof" in text
    }
    assert postgres_only  # the detector itself must find something
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateTable

    for model in (models.HistoricalTaxTransaction, models.HistoricalTaxFiling):
        on_sqlite = str(CreateTable(model.__table__).compile(dialect=sqlite.dialect()))
        on_postgres = str(
            CreateTable(model.__table__).compile(dialect=postgresql.dialect())
        )
        for name in model.__table__.constraints:
            if name.name in postgres_only:
                assert name.name not in on_sqlite, name.name
                assert name.name in on_postgres, name.name


def test_history_totals_do_not_require_box_values() -> None:
    source, _, _ = _history_source()
    assert "box_values IS NOT NULL" not in source
    assert "json_typeof(box_values) = 'object'" in source


def test_history_tables_hold_no_proof_column_and_no_ledger_link() -> None:
    forbidden_fragments = ("evidence_ref", "proof", "late_original", "basis_evidence")
    for model in (models.HistoricalTaxTransaction, models.HistoricalTaxFiling):
        names = set(model.__table__.c.keys())
        for fragment in forbidden_fragments:
            assert not [name for name in names if fragment in name], model.__name__
        assert "journal_entry_id" not in names
        assert "fiscal_period_id" not in names
        for constraint in model.__table__.foreign_key_constraints:
            referenced = {element.column.table.name for element in constraint.elements}
            assert referenced <= {
                "tenants",
                "tax_jurisdictions",
                "tax_codes",
                "historical_tax_filings",
            }, model.__name__
    migration_text = HISTORY_MIGRATION.read_text(encoding="utf-8")
    for fragment in forbidden_fragments:
        assert fragment not in migration_text


def test_history_has_no_create_function_and_the_reads_never_write() -> None:
    from dotmac_tax import history

    public = {name for name in history.__all__ if name[:1].islower()}
    assert public == {
        "list_historical_tax_filings",
        "list_historical_tax_transactions",
        "mask_tax_number",
        "read_historical_counterparty_tax_number",
        "summarize_historical_tax",
    }
    tree = ast.parse((SOURCE / "history.py").read_text(encoding="utf-8"))
    attributes = {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert attributes.isdisjoint(
        {"add", "add_all", "flush", "commit", "rollback", "merge", "delete"}
    )
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert imported.isdisjoint({"insert", "update", "delete"})


def test_history_source_names_no_earlier_system() -> None:
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            SOURCE / "history.py",
            HISTORY_MIGRATION,
        )
    )
    for forbidden in ("Dotmac", "dotmac_erp", "dotmac_sub", "ERP v1"):
        assert forbidden not in text
