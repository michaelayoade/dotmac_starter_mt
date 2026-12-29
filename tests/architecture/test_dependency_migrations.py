"""A module's dependencies must be migrated where it is installed."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from dotmac_approvals.manifest import module as approvals
from dotmac_expenses.manifest import module as expenses
from dotmac_files.manifest import module as files
from dotmac_kernel.migrations.gate import version_locations_from_ini
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_numbering.manifest import module as numbering
from dotmac_party.manifest import module as party

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / "packages/dotmac-files/src/dotmac_files/migrations/versions"
EXPENSES = ROOT / "packages/dotmac-expenses/src/dotmac_expenses/migrations/versions"


#: Expenses' other dependencies, always composed, so only files is varied.
OTHERS = [approvals, numbering, party]
OTHER_LOCATIONS = [
    ROOT / f"packages/dotmac-{name}/src/dotmac_{name}/migrations/versions"
    for name in ("approvals", "numbering", "party")
]


def _gate():
    spec = importlib.util.spec_from_file_location(
        "migration_gate_under_test", ROOT / "scripts/migration_gate.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check(modules, locations, *planes):
    selections = (
        *(ModulePlaneSelection(module="files", planes=(plane,)) for plane in planes),
        *(
            ModulePlaneSelection(module=other.code, planes=(ModulePlane.TENANT,))
            for other in OTHERS
        ),
    )
    return _gate().dependency_migration_violations(
        [*modules, *OTHERS], [*locations, *OTHER_LOCATIONS], selections
    )


def test_composed_lower_lineage_on_the_same_plane_is_accepted() -> None:
    assert _check([expenses, files], [EXPENSES, FILES], ModulePlane.TENANT) == []


@pytest.mark.parametrize(
    ("modules", "locations", "plane", "needle"),
    [
        ([expenses], [EXPENSES], ModulePlane.TENANT, "not installed"),
        ([expenses, files], [EXPENSES], ModulePlane.TENANT, "not composed"),
        ([expenses, files], [EXPENSES, FILES], ModulePlane.PLATFORM, "tenant plane"),
    ],
)
def test_a_dependency_without_its_migrations_is_refused(
    modules, locations, plane, needle: str
) -> None:
    violations = _check(modules, locations, plane)
    assert len(violations) == 1 and needle in violations[0], violations


def test_the_reference_assembly_passes_and_the_gate_fails_when_it_would_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _gate()
    locations = version_locations_from_ini(ROOT / "alembic.ini")
    assert (
        gate.dependency_migration_violations(
            gate.assembly.modules, locations, gate.assembly.module_planes
        )
        == []
    )
    assert gate.main() == 0
    monkeypatch.setattr(gate, "dependency_migration_violations", lambda *_: ["planted"])
    assert gate.main() == 1
