"""Structural canaries for qualification evidence and decisions."""

from __future__ import annotations

import ast
import importlib.util
import inspect
from pathlib import Path
from unittest.mock import MagicMock

from dotmac_kernel.namespaces import (
    MIGRATION_OWNER_LEDGER,
    QUALIFICATION_MIGRATION_OWNER,
)
from dotmac_qualification import models, service
from dotmac_qualification.manifest import module

ROOT = Path(inspect.getfile(service)).parent
MIGRATION = ROOT / "migrations/versions/qu_0001_qualification_evidence.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_manifest_and_tenant_plane_are_exact() -> None:
    assert QUALIFICATION_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert (
        module.code,
        module.short_code,
        module.migration_prefix,
        module.db_schema,
    ) == ("qualification", "qual", "qu", "mod_qual")
    assert tuple(module.tables) == (
        "qualification_cases",
        "qualification_evidence",
        "qualification_decisions",
        "coverage_areas",
        "coverage_checks",
        "building_requests",
    )
    for name in module.tables:
        table = models.metadata_table(name)
        assert table.schema == "mod_qual"
        assert table.c.tenant_id.nullable is False
        unique_columns = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in unique_columns


def test_boundary_keeps_observation_separate_from_decision_and_network_state() -> None:
    evidence = set(models.QualificationEvidence.__table__.c.keys())
    decision = set(models.QualificationDecision.__table__.c.keys())
    assert {"observed_at", "valid_until", "source_type", "facts"} <= evidence
    assert {"outcome", "decided_at", "expires_at", "rationale"} <= decision
    forbidden = {
        "coverage_status",
        "network_status",
        "latitude",
        "longitude",
        "device_id",
        "nas_id",
        "service_status",
    }
    assert not forbidden & (evidence | decision)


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
                    and not imported.startswith(
                        ("dotmac_qualification", "dotmac_kernel")
                    )
                )


def _done_by_every_step() -> tuple[set[str], str]:
    """The tables every step creates, and every statement every step runs: run
    against a recorder, since a step may write its statements in a loop."""
    tables: set[str] = set()
    statements: list[str] = []
    for path in sorted(MIGRATION.parent.glob("qu_*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        step = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(step)
        step.op = MagicMock()
        if hasattr(step, "require_prerequisites"):
            step.require_prerequisites = MagicMock()
        step.upgrade()
        tables |= {made.args[0] for made in step.op.create_table.call_args_list}
        statements += [str(run.args[0]) for run in step.op.execute.call_args_list]
    return tables, "\n".join(statements)


def test_every_table_of_every_step_is_forced_rls_and_passes_the_gate() -> None:
    tables, source = _done_by_every_step()
    # nothing a step creates stays outside the manifest, and so outside the check
    assert tables == set(module.tables)
    for table in module.tables:
        qualified = f"mod_qual.{table}"
        assert f"{qualified} ENABLE ROW LEVEL SECURITY" in source
        assert f"{qualified} FORCE ROW LEVEL SECURITY" in source
        assert f"CREATE POLICY {table}_tenant_isolation" in source
        assert f"ON {qualified} TO app_user" in source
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


def test_warrant_read_is_read_only_and_exposes_no_evidence() -> None:
    from dotmac_qualification import contracts

    tree = ast.parse((ROOT / "service.py").read_text(encoding="utf-8"))
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    for name in ("read_decision", "verify_warrant"):
        called = {
            node.func.attr
            for node in ast.walk(functions[name])
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not called & {"add", "flush", "delete", "commit", "rollback"}
        keyword_only = {argument.arg for argument in functions[name].args.kwonlyargs}
        assert "scope" in keyword_only
    # The verifier supplies its own instant; the module reads no clock here.
    verify = functions["verify_warrant"]
    assert "at" in {argument.arg for argument in verify.args.kwonlyargs}
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "now"
        for node in ast.walk(verify)
    )

    fields = set(contracts.DecisionRead.__slots__)
    assert fields == {
        "decision_id",
        "case_id",
        "subject_reference",
        "specification_reference",
        "outcome",
        "decided_at",
        "expires_at",
    }
