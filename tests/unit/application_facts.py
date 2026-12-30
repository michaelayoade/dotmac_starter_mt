"""``python -m tests.unit.application_facts app.erp``: what an application's own
list says of itself, as JSON, for test_applications.

A program of its own: what an application declares is global to a process, and
which files are loaded can only be asked in a fresh one. No database, and
nothing is started. It names no module, so it is right for every later list.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence, Set
from typing import Any
from unittest.mock import patch


def _not_bound() -> list[str]:
    """Each loaded package that says at start what the application must connect,
    and what it misses."""
    said = []
    for name, module in sorted(sys.modules.items()):
        require: Callable[[], None] | None = vars(module).get("require_bound")
        if require is None or getattr(require, "__module__", "") != name:
            continue
        try:
            require()
        except RuntimeError as error:
            said.append(str(error))
    return said


def _start(package: str) -> dict[str, Any]:
    """What ``app.frame.start`` hands to the kernel's start check."""
    from app.frame import start

    given: dict[str, Any] = {}

    def run(
        argv: Sequence[str],
        *,
        url: str,
        load_scripts: Callable[[], Any],
        upgrade_command: str,
        modules: Set[str],
        application: str,
    ) -> None:
        scripts = load_scripts()
        given.update(
            argv=list(argv),
            modules=sorted(modules),
            upgrade=upgrade_command,
            application=application,
            heads=sorted(scripts.get_heads()),
            lineages=sorted(
                {
                    label
                    for revision in scripts.walk_revisions()
                    for label in revision.branch_labels
                }
            ),
        )

    with patch.object(start, "run", run):
        start.main([package, "python", "-m", "app.frame.jobs", package])
    return given


def facts(package: str) -> dict[str, Any]:
    from dotmac_kernel.modules import ModuleRegistry
    from dotmac_kernel.permission_provisioning import catalogue_of_assembly
    from dotmac_kernel.planes import ModulePlane
    from dotmac_kernel.role_pack import place
    from dotmac_staff_workspace.packs import standard_pack

    from app.frame.application import application_of, assembly_in

    application, assembly = application_of(package), assembly_in(package)
    started = _start(package)
    registry = ModuleRegistry(assembly.modules)
    running = registry.startup_order()
    branches = {m.migration_branch for m in running if m.migration_branch}
    placed = place(standard_pack(), catalogue_of_assembly(assembly))
    return {
        "loaded": sorted(name for name in sys.modules if name.split(".")[0] == "app"),
        "packages": sorted(
            {n.split(".")[0] for n in sys.modules if n.startswith("dotmac_")}
        ),
        "name": assembly.name,
        "running": sorted(registry.codes()),
        "jobs": sorted({m.code for m in running if m.jobs}),
        "tables_of_everybody": sorted(
            one.module
            for one in assembly.module_planes
            if ModulePlane.PLATFORM in one.planes
        ),
        "switched_off": sorted(assembly.disabled_modules),
        "start": started,
        "no_folder": sorted(branches - set(started["lineages"])),
        "tables_without_lineage": sorted(
            m.code for m in running if m.tables and not m.migration_branch
        ),
        "unmet": [list(one) for one in registry.contributions.unmet()],
        "not_bound": _not_bound(),
        "sign_in_refused": [
            said for check in assembly.startup_checks for said in check()
        ],
        "rights": {
            role: len(placed.roles.get(role, ()))
            for block in application.blocks
            for role in block.roles
        },
    }


if __name__ == "__main__":
    print("\nFACTS " + json.dumps(facts(sys.argv[1])))
