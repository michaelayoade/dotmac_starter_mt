"""Structural canaries for reusable Surveys/CSAT ownership (ADR-0035)."""

from __future__ import annotations

import ast
import inspect
import tomllib
from pathlib import Path

from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER, SURVEYS_MIGRATION_OWNER
from dotmac_surveys import models, service
from dotmac_surveys.manifest import module

from tests.architecture.module_lineage import (
    created_tables,
    lineage,
    unprotected,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "packages/dotmac-surveys"
MODULE_ROOT = Path(inspect.getfile(service)).parent
MIGRATION = MODULE_ROOT / "migrations/versions/sv_0001_surveys.py"


def test_manifest_matches_the_immutable_namespace_allocation() -> None:
    assert SURVEYS_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert module.short_code == SURVEYS_MIGRATION_OWNER.owner == "surveys"
    assert module.migration_prefix == SURVEYS_MIGRATION_OWNER.prefix == "sv"
    assert module.migration_branch == SURVEYS_MIGRATION_OWNER.branch_label
    assert models.SCHEMA == SURVEYS_MIGRATION_OWNER.db_schema == "mod_surveys"


def test_the_module_is_tenant_only_and_declares_every_owned_table() -> None:
    assert module.tables == models.TENANT_TABLES
    assert created_tables(lineage(MIGRATION.parent)) == set(module.tables)
    assert module.platform_tables == ()


def test_every_table_is_tenant_scoped_and_every_internal_fk_carries_tenant() -> None:
    for model in models.TENANT_MODELS:
        tenant = model.__table__.c["tenant_id"]
        assert tenant.nullable is False, model.__name__
        for constraint in model.__table__.foreign_key_constraints:
            targets = {element.target_fullname for element in constraint.elements}
            if any(target.startswith(f"{models.SCHEMA}.") for target in targets):
                assert "tenant_id" in constraint.column_keys, (
                    f"{model.__name__}.{constraint.name} omits tenant_id"
                )


def test_product_subjects_and_delivery_do_not_leak_into_the_shared_schema() -> None:
    forbidden = {
        "subscriber_id",
        "customer_id",
        "person_id",
        "employee_id",
        "ticket_id",
        "work_order_id",
        "service_id",
        "conversation_id",
        "notification_id",
        "agent_id",
        "technician_id",
        "email",
        "phone",
        "channel",
        "provider",
        "delivery_status",
    }
    for model in models.TENANT_MODELS:
        leaked = forbidden & set(model.__table__.c.keys())
        assert not leaked, f"{model.__name__} owns product columns {sorted(leaked)}"


def test_opaque_subject_fields_have_no_product_foreign_keys() -> None:
    invitation = models.SurveyInvitation.__table__
    for column in ("recipient_ref", "source_owner", "source_event_id", "subject_ref"):
        assert column in invitation.c
        assert not invitation.c[column].foreign_keys


def test_the_package_imports_no_product_or_sibling_module() -> None:
    forbidden_roots = {
        "app",
        "dotmac_sub",
        "dotmac_erp",
        "dotmac_crm",
        "dotmac_ticketing",
        "dotmac_projects",
        "dotmac_inbox",
        "dotmac_integration",
    }
    links: set[str] = set()
    imported: set[str] = set()
    for path in MODULE_ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # a link says the modules it joins and runs only where all of them do:
        # it may import those, and nothing may import it
        joined = {
            f"dotmac_{name.value}"
            for node in ast.walk(tree)
            if isinstance(node, ast.keyword)
            and node.arg == "joins"
            and isinstance(node.value, ast.Tuple)
            for name in node.value.elts
            if isinstance(name, ast.Constant)
        }
        if joined:
            links.add(path.stem)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
                if node.module.startswith("dotmac_surveys"):
                    names += [f"{node.module}.{alias.name}" for alias in node.names]
            else:
                continue
            roots = {name.split(".")[0] for name in names}
            leaked = (roots & forbidden_roots) - joined
            assert not leaked, f"{path.name}: {leaked}"
            imported |= {
                name.split(".")[-1]
                for name in names
                if name.startswith("dotmac_surveys.")
            }
    assert not links & imported, f"a link is imported: {links & imported}"


def test_services_flush_but_never_own_transactions_or_delivery() -> None:
    source = (MODULE_ROOT / "service.py").read_text(encoding="utf-8")
    for forbidden in (
        ".commit(",
        ".rollback(",
        "SessionLocal(",
        "sessionmaker(",
        "httpx",
        "requests",
        "Notification",
        "send_message",
    ):
        assert forbidden not in source
    assert ".flush(" in source


def test_the_migration_enables_and_forces_rls_on_every_table() -> None:
    chain = lineage(MIGRATION.parent)
    for table in models.TENANT_TABLES:
        assert unprotected(chain, "mod_surveys", table) == [], table
    # The root's three may be deleted from; rating settings, added later, not.
    for table in ("surveys", "survey_invitations", "survey_responses"):
        assert (
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON mod_surveys.{table} TO app_user;"
            in chain[0]
        )


def test_the_root_revision_declares_and_verifies_its_prerequisites() -> None:
    tree = ast.parse(MIGRATION.read_text(encoding="utf-8"))
    requires = next(
        tuple(ast.literal_eval(node.value))
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "REQUIRES"
    )
    # The module asks for what all its revisions ask for.
    declared = {
        name
        for path in MIGRATION.parent.glob("sv_*.py")
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "REQUIRES"
        for name in ast.literal_eval(node.value)
    }
    assert declared == set(module.requires)
    assert set(requires) <= declared
    source = MIGRATION.read_text(encoding="utf-8")
    assert "depends_on = resolve_depends_on(REQUIRES)" in source
    assert "require_prerequisites(op.get_bind(), REQUIRES)" in source


def test_the_reference_assembly_does_not_claim_candidate_adoption() -> None:
    """Adoption is composition plus a named consumer, not an allowlist row.

    This asserted absence from `alembic.ini` AND from
    `.github/release-modules.json`, which made a publication permission read as
    an adoption claim. Michael's 2026-08-21 release authorization separates
    them: an artifact on the private index composes nothing, runs no migration
    and moves no authority.

    So the lineage assertion stays and the allowlist clause is replaced by the
    dossier's `contract_consumers`, which is what an adoption claim actually
    looks like. `test_distribution_runtime_and_dossier_versions_agree` below
    asserts the same emptiness independently.
    """
    alembic = (REPO_ROOT / "alembic.ini").read_text(encoding="utf-8")
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())
    assert "dotmac-surveys" not in alembic
    assert dossier["contract_consumers"] == []


def test_distribution_runtime_and_dossier_versions_agree() -> None:
    manifest = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())
    declared = manifest["tool"]["poetry"]["version"]

    import dotmac_surveys

    assert dotmac_surveys.__version__ == declared
    assert module.version == declared
    assert dossier["package"] == "dotmac-surveys"
    assert dossier["status"] == "audit-complete"
    assert dossier["source_mode"] == "product-first"
    assert dossier["contract_consumers"] == []
    assert dossier["candidate_consumers"] == ["dotmac_sub", "dotmac_erp"]
