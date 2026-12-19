"""Static proofs for ``dt_0004_definer_pg_temp`` (durable-timers 0.1.0a4).

Every timer function that runs with its owner's rights must end up with the
unquoted lookup path ``pg_catalog, pg_temp``. The behaviour is proven on
PostgreSQL in ``tests/test_durable_timers_definer_pg_temp.py``; these checks
pin the migration's shape and carry in-test negative controls: each rule is
shown to fail on a planted defect, so a green result is not a check that
cannot fail.
"""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
VERSIONS = (
    REPO_ROOT
    / "packages/dotmac-durable-timers/src/dotmac_durable_timers/migrations/versions"
)
DT_0001 = VERSIONS / "dt_0001_durable_timers.py"
DT_0004 = VERSIONS / "dt_0004_definer_pg_temp.py"


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_dt_under_test_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dt_0001_signature_constants() -> tuple[str, ...]:
    tree = ast.parse(DT_0001.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id.endswith("_SIG")
        ):
            found.append(ast.literal_eval(node.value))
    return tuple(found)


def _function_name(signature: str) -> str:
    return signature.split("(", 1)[0]


def pin_problems(sql: str, signatures: tuple[str, ...]) -> list[str]:
    """Every defect that would leave a function unpinned or quoted."""
    problems: list[str] = []
    for signature in signatures:
        if f"'{signature}'" not in sql:
            problems.append(f"signature not handled: {signature}")
    if "SET search_path = pg_catalog, pg_temp" not in sql:
        problems.append("the unquoted pg_catalog, pg_temp value is absent")
    if re.search(r"search_path\s*=\s*'[^']*pg_catalog", sql):
        problems.append("the value is quoted (one bogus schema name)")
    return problems


def test_dt_0004_shape() -> None:
    migration = _load(DT_0004)
    assert migration.revision == "dt_0004_definer_pg_temp"
    assert len(migration.revision) <= 32
    assert migration.down_revision == "dt_0003_typed_claim"
    assert migration.branch_labels is None
    assert migration.depends_on is None
    assert migration.COMMON_REQUIRES == ()
    assert migration.TENANT_REQUIRES == ()
    assert migration.PLATFORM_REQUIRES == ()
    # Signatures equal the dt_0001 constants exactly.
    assert set(migration.SIGNATURES) == set(_dt_0001_signature_constants())
    assert len(migration.SIGNATURES) == 6

    sql = migration.upgrade_sql()
    assert pin_problems(sql, migration.SIGNATURES) == []
    # ALTER only: no DDL that could move owner, privileges or bodies.
    assert not re.search(r"\b(CREATE|GRANT|REVOKE)\b", sql, re.IGNORECASE)
    assert not re.search(r"\bOWNER\s+TO\b", sql, re.IGNORECASE)
    assert not re.search(r"\bDROP\b|\bDELETE\b|\bINSERT\b|\bUPDATE\b", sql)
    # Every ALTER sits behind the catalog guard; a post-condition is present.
    alter = sql.index("EXECUTE 'ALTER FUNCTION '")
    guard = sql.index("pg_catalog.to_regprocedure(sig) IS NOT NULL")
    assert guard < alter
    assert sql.count("ALTER FUNCTION") == 1
    assert "dt_0004 failed: owner-rights function(s) not pinned" in sql
    assert "fingerprint_after IS DISTINCT FROM fingerprint_before" in sql
    # No percent signs and no colon-prefixed names: the text is passed through
    # the driver untouched.
    assert "%" not in sql and not re.search(r"(?<![:\w]):\w", sql)

    down = migration.downgrade_sql()
    assert "SET search_path = ''" in down
    assert not re.search(r"\b(CREATE|GRANT|REVOKE)\b", down, re.IGNORECASE)


def test_dt_0004_imports_nothing_from_the_kernel() -> None:
    tree = ast.parse(DT_0004.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "alembic"}, imported


def test_every_owner_rights_function_in_the_lineage_is_pinned_by_dt_0004() -> None:
    """A later revision that adds an owner-rights function must also pin it."""
    migration = _load(DT_0004)
    pinned = {_function_name(signature) for signature in migration.SIGNATURES}
    created: set[str] = set()
    for path in sorted(VERSIONS.glob("dt_*.py")):
        if path == DT_0004:
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(
            r"CREATE (?:OR REPLACE )?FUNCTION (mod_timers\.\w+)\((.*?)\$fn\$",
            text,
            re.DOTALL,
        ):
            if "SECURITY DEFINER" in match.group(2).upper():
                created.add(match.group(1))
    assert created == pinned


def test_negative_control_dropping_one_pin_is_detected() -> None:
    migration = _load(DT_0004)
    sql = migration.upgrade_sql()
    for signature in migration.SIGNATURES:
        mutated = sql.replace(f"'{signature}'", "'mod_timers.not_a_function()'")
        assert pin_problems(mutated, migration.SIGNATURES), signature


def test_negative_control_quoting_the_value_is_detected() -> None:
    migration = _load(DT_0004)
    mutated = migration.upgrade_sql().replace(
        "SET search_path = pg_catalog, pg_temp",
        "SET search_path = 'pg_catalog, pg_temp'",
    )
    problems = pin_problems(mutated, migration.SIGNATURES)
    assert any("quoted" in problem for problem in problems)
    assert any("absent" in problem for problem in problems)


def test_negative_control_the_empty_path_is_not_accepted_as_final() -> None:
    migration = _load(DT_0004)
    assert pin_problems(migration.downgrade_sql(), migration.SIGNATURES), (
        "the downgrade text (empty path) must not satisfy the upgrade rule"
    )
