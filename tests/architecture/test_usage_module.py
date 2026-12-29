"""Structural canaries for normalized usage ownership."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER, USAGE_MIGRATION_OWNER
from dotmac_usage import counting, models
from dotmac_usage.manifest import module

ROOT = Path(inspect.getfile(counting)).parent
MIGRATION = ROOT / "migrations/versions/us_0001_usage_facts.py"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_manifest_and_secure_plane_are_exact() -> None:
    assert USAGE_MIGRATION_OWNER in MIGRATION_OWNER_LEDGER
    assert (
        module.code,
        module.short_code,
        module.migration_prefix,
        module.db_schema,
    ) == ("usage", "usage", "us", "mod_usage")
    assert tuple(module.tables) == (
        "usage_session_reports",
        "usage_days",
        "usage_day_corrections",
        "usage_meters",
        "usage_accepted_months",
        "usage_feed_places",
    )
    assert tuple(module.platform_tables) == ()
    for name in module.tables:
        table = models.metadata_table(name)
        assert table.schema == "mod_usage"
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques


def test_usage_is_normalized_and_not_raw_aaa_or_rating() -> None:
    forbidden = {
        "nas_ip",
        "calling_station_id",
        "framed_ip_address",
        "radius_packet",
        "password",
        "rate",
        "price",
        "currency",
        "tax",
        "invoice_id",
    }
    columns = {
        column.name
        for name in module.tables
        for column in models.metadata_table(name).columns
    }
    assert not columns & forbidden


def test_service_is_flush_only_and_package_independent() -> None:
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"commit", "rollback"}
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name == "app" or name.startswith("app."):
                    offenders.append(name)
                if name.startswith("dotmac_") and not name.startswith(
                    ("dotmac_usage", "dotmac_kernel")
                ):
                    offenders.append(name)
    assert not offenders


def _said(path: Path) -> str:
    """A migration's source, with the statements it writes once for each table
    of its ``_TABLES`` written out."""
    source = path.read_text(encoding="utf-8")
    if "ALTER TABLE {name} ENABLE ROW LEVEL SECURITY" not in source:
        return source
    tables = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(getattr(target, "id", "") == "_TABLES" for target in node.targets)
    )
    return source + "".join(
        source.replace("{name}", f"mod_usage.{table}").replace("{table}", table)
        for table in tables
    )


def test_root_migration_declares_the_whole_forced_rls_plane() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assigned = {
        target.id: node.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert ast.literal_eval(assigned["revision"]) == "us_0001_usage_facts"
    assert ast.literal_eval(assigned["down_revision"]) is None
    assert ast.literal_eval(assigned["branch_labels"]) == ("usage",)
    assert ast.literal_eval(assigned["REQUIRES"]) == tuple(module.requires)
    said = "\n".join(_said(path) for path in MIGRATION.parent.glob("us_*.py"))
    for table in module.tables:
        qualified = f"mod_usage.{table}"
        assert f"{qualified} ENABLE ROW LEVEL SECURITY" in said
        assert f"{qualified} FORCE ROW LEVEL SECURITY" in said
        assert f"CREATE POLICY {table}_tenant_isolation" in said
        assert f"ON {qualified} TO app_user" in said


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
