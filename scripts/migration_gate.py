#!/usr/bin/env python3
"""Composed migration gate for THIS assembly (ADR-0006 D1, item 6).

Loads every version location the assembly's Alembic config selects, attributes
each to a registered migration owner, and refuses the composition on a
duplicate revision, prefix, branch label, schema claim or table ownership —
plus the lineage and full-qualification rules D1 states alongside them.

Runs before an image can be built (`make check`, and the `migration-gate`
matrix entry in CI): a composition fault must fail here, in a cheap static
step, and never during a deploy against a real database.

Everything-by-config: `ALEMBIC_INI` overrides the config it reads (default
`<repo>/alembic.ini`) and `GATE_DATABASE_URL` the placeholder URL below, so a
deployment composing a different set of version locations gates the set it
actually ships.

Exit codes: 0 = composable, 1 = violations (printed), 2 = bad invocation.
"""

from __future__ import annotations

import ast
import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# Reading the manifests means importing the feature packages, and
# `dotmac_kernel.db` builds the SQLAlchemy engine at import. This gate is
# STATIC — it never connects — so pin a well-formed but unroutable placeholder
# exactly as `tests/conftest.py` and `scripts/consumer_boot_check.sh` do: the
# engine constructs, and any accidental connection fails fast instead of
# reaching a real database from a CI lint step. Must run before the first
# `dotmac_kernel` import, which freezes `settings`.
_PLACEHOLDER_DB_URL = os.getenv(
    "GATE_DATABASE_URL",
    "postgresql+psycopg://migration-gate:migration-gate@127.0.0.1:59999/gate",
)
os.environ.setdefault("DATABASE_URL", _PLACEHOLDER_DB_URL)
os.environ.setdefault("PLATFORM_DATABASE_URL", _PLACEHOLDER_DB_URL)

from dotmac_kernel.migrations.gate import (  # noqa: E402
    run_gate,
    version_locations_from_ini,
)
from dotmac_kernel.modules import ModuleManifest  # noqa: E402

# Gate the SAME composition the app boots — `app.assembly`'s spec, not
# `load_manifests(FEATURE_MODULES)`. That earlier spelling covered the
# assembly's own features only, so the first INSTALLED MODULE's lineage was
# unattributable: its branch label was "not registered" because the module
# declaring it was never in the set the gate built its registry from. A gate
# that checks a different composition than the one that ships is not a gate.
from app.assembly import assembly  # noqa: E402

# Gate the composition the app boots INCLUDING its prerequisite answers. A
# composed module declares the database effects it needs; this assembly's
# binding of those effects to revisions is part of the composition, so a gate
# run without it would report every requirement as unbound and check nothing
# useful. Same source `alembic/env.py` installs at runtime.
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS  # noqa: E402


def _branch_labels(locations: Iterable[Path]) -> set[str]:
    labels: set[str] = set()
    for location in locations:
        for path in Path(location).glob("*.py"):
            for node in ast.parse(path.read_text("utf-8")).body:
                if isinstance(node, ast.Assign) and any(
                    getattr(target, "id", None) == "branch_labels"
                    for target in node.targets
                ):
                    value = ast.literal_eval(node.value)
                    labels.update([value] if isinstance(value, str) else value or ())
    return labels


def _planes(manifest, selections) -> set[str]:
    for selection in selections:
        if selection.module == manifest.code:
            return {plane.value for plane in selection.planes}
    declared = (("tenant", manifest.tables), ("platform", manifest.platform_tables))
    return {name for name, tables in declared if tables}


def dependency_migration_violations(
    modules: Sequence, locations: Iterable[Path], module_planes: Iterable = ()
) -> list[str]:
    """Every dependency of an installed module migrates here, on the same planes.

    A module's ``dependencies`` are only useful if the lower module's tables
    exist: its lineage must be composed, and a tenant-side module cannot rest
    on one installed only on the platform side (ADR-0024 section 16).
    """
    modules = [m for m in modules if isinstance(m, ModuleManifest)]
    installed = {m.code: m for m in modules}
    labels = _branch_labels(locations)
    selections = tuple(module_planes)
    found: list[str] = []
    for upper in modules:
        for code in upper.dependencies:
            lower = installed.get(code)
            if lower is None:
                found.append(f"{upper.code} depends on {code}, which is not installed")
                continue
            if not lower.migration_branch:
                continue
            if lower.migration_branch not in labels:
                found.append(
                    f"{upper.code} depends on {code}, whose migrations "
                    "are not composed"
                )
            missing = _planes(upper, selections) - _planes(lower, selections)
            if missing:
                found.append(
                    f"{upper.code} depends on {code}, which is not installed on "
                    f"the {', '.join(sorted(missing))} plane"
                )
    return found


def main() -> int:
    ini_path = Path(os.getenv("ALEMBIC_INI") or (REPO_ROOT / "alembic.ini"))
    if not ini_path.is_file():
        print(f"alembic config not found: {ini_path}", file=sys.stderr)
        return 2
    locations = version_locations_from_ini(ini_path)
    if not locations:
        print(f"{ini_path} selects no version_locations", file=sys.stderr)
        return 2
    report = run_gate(
        assembly.modules,
        locations,
        bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        module_planes=assembly.module_planes,
    )
    print(report.render())
    dependencies = dependency_migration_violations(
        assembly.modules, locations, assembly.module_planes
    )
    for violation in dependencies:
        print(f"module dependency: {violation}", file=sys.stderr)
    return 0 if report.ok and not dependencies else 1


if __name__ == "__main__":
    raise SystemExit(main())
