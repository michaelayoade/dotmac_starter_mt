"""Derive the full module set from what is on disk, not from a typed list."""

from __future__ import annotations

import dataclasses
import importlib
import tomllib
from ipaddress import ip_network
from pathlib import Path

from dotmac_kernel.assembly import RequestEvidenceConfigurationV1
from dotmac_kernel.migrations import versions_dir
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlaneSelection, supported_plane_sets
from dotmac_kernel.request_evidence import TrustedProxyPolicy

from app.assembly import assembly
from app.example.assembly import assembly as example

ROOT = Path(__file__).resolve().parents[2]

_VENDOR_CONTRACT = "The assembly must not install vendor-only modules"


def vendor_only_packages() -> frozenset[str]:
    """The vendor-only list has one owner: the import-linter contract."""
    with (ROOT / "pyproject.toml").open("rb") as handle:
        contracts = tomllib.load(handle)["tool"]["importlinter"]["contracts"]
    (contract,) = (c for c in contracts if c["name"] == _VENDOR_CONTRACT)
    return frozenset(contract["forbidden_modules"])


def manifest_packages() -> tuple[str, ...]:
    return tuple(
        sorted(p.parent.name for p in ROOT.glob("packages/*/src/*/manifest.py"))
    )


def installable() -> dict[str, ModuleManifest]:
    """Package name to manifest, for every module that may be installed."""
    vendor = vendor_only_packages()
    return {
        package: importlib.import_module(f"{package}.manifest").module
        for package in manifest_packages()
        if package not in vendor
    }


def full_assembly():
    """Every installable module, in the form an application loads it.

    Several modules come in more than one form: the bare manifest of its package
    and one with its pages and links. Other modules name records of the second
    form, so the bare ones together are no application and are refused at start.
    The example application says which form is loaded; a module it leaves out is
    added from its own manifest.

    A selectable module gets its widest supported plane set; a choice the
    reference assembly already made stands.
    """
    present = {getattr(m, "code", None) for m in example.modules}
    added = [m for m in installable().values() if m.code not in present]
    chosen = {s.module: s for s in assembly.module_planes}
    planes = tuple(chosen.values()) + tuple(
        ModulePlaneSelection(
            module=m.code, planes=max(supported_plane_sets(m), key=len)
        )
        for m in (*example.modules, *added)
        if isinstance(m, ModuleManifest)
        and m.code not in chosen
        and len(supported_plane_sets(m)) > 1
    )
    return dataclasses.replace(
        example,
        modules=[*example.modules, *added],
        # Sign-in is limited per address, so the proxy is named; a
        # documentation range stands for it.
        request_evidence=RequestEvidenceConfigurationV1(
            trusted_proxies=TrustedProxyPolicy(networks=(ip_network("192.0.2.0/24"),))
        ),
        module_planes=planes,
        # This assembly serves everything installed, so it opts in to every
        # public path a composed module declares.
        public_route_paths=example.public_route_paths
        | {
            route.path
            for manifest in added
            for public in manifest.public_routes
            for route in public.router.routes
        },
    )


def version_locations() -> tuple[Path, ...]:
    """Kernel, assembly, then one lineage directory per stateful module code.

    Several packages may declare one module (the core and its screens). The
    lineage is shipped by exactly one of them; none or two is refused.
    """
    shipped: dict[str, list[Path]] = {}
    for package, manifest in installable().items():
        if manifest.is_stateful:
            source = Path(importlib.import_module(package).__file__).parent
            found = shipped.setdefault(manifest.code, [])
            if (source / "migrations/versions").is_dir():
                found.append(source / "migrations/versions")
    wrong = sorted(code for code, found in shipped.items() if len(found) != 1)
    if wrong:
        raise RuntimeError(f"not exactly one migration lineage for: {wrong}")
    return (
        versions_dir(),
        ROOT / "alembic/versions",
        *(found[0] for found in shipped.values()),
    )
