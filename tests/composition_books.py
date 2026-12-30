"""The books of milestone M3 as an application of their own, loaded from the
modules' own declarations and nothing of ``app/``.

    python tests/composition_books.py

``--off``: the same with accounting installed and switched off.
``--alone``: bookkeeping and only what it needs itself.

Accounting that takes in daily totals (``--plain``: bookkeeping alone),
approvals, numbering and the integrator, with the
connector that reads another application's feed. It composes, or says why not,
and prints what an application still has to give. No database is opened; it
needs the addresses the kernel reads on import.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

#: The modules of the set, each by the expression that makes its manifest.
LISTED: dict[str, str] = {
    "accounting": "dotmac_accounting.totals_flow:module_with_totals",
    "approvals": "dotmac_approvals.reminders:module_with_reminders",
    "integration": "dotmac_integration.manifest:module",
    "numbering": "dotmac_numbering.manifest:module",
}
CONNECTOR = "app_feed"
#: What every application has from the kernel.
KERNEL = (
    ("dotmac_kernel.places_web", "places_modules"),
    ("dotmac_kernel.calendar_web", "calendar_module"),
)


def _made(where: str) -> Any:
    module, _, name = where.partition(":")
    return getattr(importlib.import_module(module), name)


def modules() -> tuple[list[Any], list[str]]:
    """The set with what its modules depend on, and the names of the latter."""
    found = {code: _made(where) for code, where in LISTED.items()}
    added: list[str] = []
    waiting = list(found.values())
    while waiting:
        manifest = waiting.pop()
        for need in (*manifest.dependencies, *manifest.tenant_dependencies):
            if need not in found:
                found[need] = _made(f"dotmac_{need}.manifest:module")
                added.append(need)
                waiting.append(found[need])
    kernel: list[Any] = []
    for module, name in KERNEL:
        made = getattr(importlib.import_module(module), name)()
        kernel += made if isinstance(made, list | tuple) else [made]
    return [*found.values(), *kernel], sorted(added)


def compose() -> Any:
    from dotmac_kernel import create_app
    from dotmac_kernel.api_documentation import environment_api_documentation_policy
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.planes import (
        ModulePlane,
        ModulePlaneSelection,
        supported_plane_sets,
    )
    from dotmac_kernel.prerequisites import PrerequisiteBinding
    from dotmac_kernel.surface_selection import SELECT_ALL

    listed, _ = modules()
    planes = []
    for manifest in listed:
        sets = supported_plane_sets(manifest)
        if len(sets) > 1:
            tenant = [one for one in sets if ModulePlane.TENANT in one] or sets
            planes.append(ModulePlaneSelection(manifest.code, min(tenant, key=len)))
    return create_app(
        ProductAssemblySpec(
            name="books",
            modules=listed,
            module_planes=tuple(planes),
            prerequisite_bindings=tuple(
                PrerequisiteBinding(name, "books_0001", "application")
                for name in sorted(
                    {n for m in listed for n in getattr(m, "runtime_requires", ())}
                )
            ),
            surface_selection=SELECT_ALL,
            api_documentation=environment_api_documentation_policy(),
            web_enabled=False,
            disabled_modules=frozenset({"accounting"} if "--off" in sys.argv else ()),
        )
    )


def unregistered() -> list[str]:
    """Settings a page of the books names that nothing registers."""
    from dotmac_kernel.settings_resolver import all_specs

    registered = {(str(spec.domain), spec.key) for spec in all_specs()}
    books = _made(LISTED["accounting"])
    return sorted(
        f"{field.area}/{field.key}"
        for page in books.settings_pages
        for field in page.fields
        if (field.area, field.key) not in registered
    )


def _vat_roles(owner: str) -> list[str]:
    from dotmac_accounting.day_vat import _tax_roles

    return sorted(_tax_roles(owner))


def missing() -> list[str]:
    """What the composed set still lacks to take a total in and close a month."""
    from dotmac_integration.capability_registry import capability_registry
    from dotmac_integration.connector_source import connector_registry
    from dotmac_kernel.booking import bound_ledger, has_books
    from dotmac_kernel.contributions import active_contributions

    lacks: list[str] = []
    if not has_books():
        lacks.append("a bound ledger")
    else:
        catalogues = getattr(bound_ledger(), "catalogues", None)
        print("ledger bound; books by role:", sorted(catalogues.owners()) or "nobody")
        # without them the VAT of every daily total would look not booked
        print("VAT of a total of billing:", _vat_roles("billing") or "no role")
    flows = {getattr(f, "code", "") for f in active_contributions("integration.flows")}
    if "--plain" not in sys.argv:
        lacks += [
            f"the flow {code}"
            for code in ("daily_totals", "control_figures")
            if code not in flows
        ]
    if not active_contributions("accounting.month_approvals"):
        lacks.append("approval of a month (approvals link)")
    plugins = connector_registry().plugins
    if CONNECTOR not in {p.manifest.connector_key for p in plugins}:
        lacks.append(
            f"the connector {CONNECTOR}: its package is not installed here "
            "(found by entry point)"
        )
    try:
        capability_registry()
    except Exception as unsaid:  # an application's own act
        lacks.append(f"the capability contracts an application declares: {unsaid}")
    return lacks


def main() -> int:
    if {"--plain", "--alone"} & set(sys.argv):
        LISTED["accounting"] = "dotmac_accounting.manifest:module"
    if "--alone" in sys.argv:
        for other in set(LISTED) - {"accounting", "numbering"}:
            del LISTED[other]
    listed, added = modules()
    print("set:", ", ".join(sorted(LISTED)), "+ connector", CONNECTOR)
    print("needed besides:", ", ".join(added) or "nothing")
    try:
        compose()
    except Exception as refused:  # the answer this file exists to give
        print(f"does not start: {type(refused).__name__}: {refused}")
        return 1
    print("composed:", len(listed), "modules")
    print("unregistered on the books' pages:", unregistered() or "none")
    if "--alone" in sys.argv:
        loaded = "dotmac_accounting.total_vat" in sys.modules
        print("the VAT of daily totals is loaded:", "yes" if loaded else "no")
        return int(loaded)
    # the roles of another application's facts need no module of theirs
    if "dotmac_billing" in sys.modules:
        print("loaded though the books need none of it: dotmac_billing")
        return 1
    for said in missing() or ["nothing"]:
        print("missing:", said)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main())
