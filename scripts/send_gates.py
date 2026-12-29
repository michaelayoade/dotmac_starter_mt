#!/usr/bin/env python3
# script-kind: developer-check
"""Every contract a connector carries out by provisioning has a gate in Starter.

The start asks the same (``dotmac_integration.equipment.require_gated``), but
only of the connectors installed where it starts, so an application that starts
here may not start where one more is installed (D-2614). This reads the
declarations of every connector in the tree, installed or not, and of every
manifest that asks for a contract or gives a gate. Nothing is composed or sent.

A gate counts only where it is there whenever the contract is: given by the
manifest that asks for the contract, or by a link that joins nothing but that
module, what it needs itself, and the integrator.

    python scripts/send_gates.py [tree]      the list; exit 1 where one is missing

A contract no module asks for is listed and is no fault: it can't be sent.
A library or a compiled part that is missing here is stood in: a declaration
uses neither. Needs this project's environment.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import os
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

ENTRY_POINTS = "dotmac_integration.connectors"
CONTRACTS_POINT = "integration.capability_contracts"
INTEGRATION = "integration"
#: What a connector or a module may need and a declaration doesn't use.
LIBRARIES = ("minio", "paramiko", "urllib3")


class _StoodIn(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, libraries: Iterable[str]) -> None:
        self.libraries = frozenset(libraries)

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        native = name.startswith("dotmac_") and name.endswith("._native")
        if native or name.split(".")[0] in self.libraries:
            return importlib.util.spec_from_loader(name, self, is_package=not native)
        return None

    def create_module(self, spec: Any) -> Any:
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module: Any) -> None:
        pass


@dataclass(frozen=True)
class Given:
    """One manifest, as far as this asks."""

    code: str
    #: What is there whenever it is: itself, what it joins, what it needs.
    beside: frozenset[str]
    asks_for: frozenset[str] = frozenset()
    gates: frozenset[str] = frozenset()
    #: What must be there for it to be.
    joins: frozenset[str] = frozenset()


def lines_of(
    carried: dict[str, set[str]], manifests: Iterable[Given]
) -> list[tuple[bool, str]]:
    """``(is it a fault, what to say)`` of each contract carried out by
    provisioning, by name."""
    given = list(manifests)
    found: list[tuple[bool, str]] = []
    for contract, connectors in sorted(carried.items()):
        said = f"{contract} ({', '.join(sorted(connectors))})"
        askers = [m for m in given if contract in m.asks_for]
        if not askers:
            found.append((False, f"{said}: no module asks for it"))
        for asker in askers:
            gates = [
                m.code
                for m in given
                if contract in m.gates
                and (m.joins or {m.code}) <= asker.beside | {INTEGRATION}
            ]
            far = [m.code for m in given if contract in m.gates]
            if gates:
                words = f"asked by {asker.code}, gate: {', '.join(sorted(set(gates)))}"
            elif far:
                words = (
                    f"NO GATE where {asker.code} is without what "
                    f"{', '.join(sorted(set(far)))} joins"
                )
            else:
                words = f"NO GATE: {asker.code} asks for it"
            found.append((not gates, f"{said}: {words}"))
    return found


def carried_out(root: Path) -> dict[str, set[str]]:
    """Contract to the connectors that carry it out by provisioning, versions a
    connection may still be pinned to included."""
    from dotmac_integration.spi import ConnectorMode

    carried: dict[str, set[str]] = {}
    for project in sorted((root / "packages").glob("*/pyproject.toml")):
        said = tomllib.loads(project.read_text(encoding="utf-8"))
        entries = said.get("tool", {}).get("poetry", {}).get("plugins", {})
        entries = entries or said.get("project", {}).get("entry-points", {})
        for target in entries.get(ENTRY_POINTS, {}).values():
            module, _, name = target.partition(":")
            plugin = getattr(importlib.import_module(module), name)
            for manifest in (plugin.manifest, *plugin.historical_manifests):
                for declared in manifest.capabilities:
                    modes = set(declared.modes or plugin.modes)
                    if ConnectorMode.PROVISION in modes:
                        carried.setdefault(declared.capability_id, set()).add(
                            manifest.connector_key
                        )
    return carried


def _contracts(entry: Any) -> frozenset[str]:
    said = entry.target
    if callable(said):
        return frozenset(one.capability_id for one in said("tree"))
    return frozenset(said[0])


def given(root: Path) -> list[Given]:
    """Every manifest of the tree that asks for a contract or gives a gate."""
    from dotmac_integration.equipment import GATE_POINT
    from dotmac_kernel.modules import ModuleManifest

    found: dict[str, Given] = {}
    for file in sorted((root / "packages").glob("*/src/dotmac_*/**/*.py")):
        parts = file.relative_to(root / "packages").with_suffix("").parts[2:]
        if {"migrations", "tests", "testing"} & set(parts):
            continue
        if "Contribution(" not in file.read_text(encoding="utf-8"):
            continue
        module = importlib.import_module(".".join(parts).removesuffix(".__init__"))
        for made in vars(module).values():
            if not isinstance(made, ModuleManifest):
                continue
            asks: frozenset[str] = frozenset()
            gates: frozenset[str] = frozenset()
            for one in made.contributions:
                if one.point == CONTRACTS_POINT:
                    asks |= _contracts(one.entry)
                elif one.point == GATE_POINT:
                    gates |= frozenset(getattr(one.entry, "capabilities", ()))
            if asks or gates:
                found[made.code] = Given(
                    made.code,
                    frozenset(
                        {
                            made.code,
                            *made.joins,
                            *made.dependencies,
                            *made.tenant_dependencies,
                        }
                    ),
                    asks,
                    gates,
                    frozenset(made.joins),
                )
    return list(found.values())


def main(root: Path) -> int:
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@127.0.0.1:1/x")
    os.environ.setdefault("TRUSTED_PROXY_NETWORKS", "192.0.2.1/32")
    sys.path[:0] = [str(p) for p in sorted((root / "packages").glob("*/src"))]
    missing = [name for name in LIBRARIES if importlib.util.find_spec(name) is None]
    sys.meta_path.insert(0, _StoodIn(missing))
    manifests, carried = given(root), carried_out(root)
    found = lines_of(carried, manifests)
    for fault, said in found:
        print(("FAULT " if fault else "      ") + said)
    faults = sum(fault for fault, _ in found)
    print(
        f"{len(carried)} contracts carried out by provisioning; "
        f"{len(manifests)} manifests ask or gate; {faults} without a gate"
    )
    # nothing read is no answer
    return 1 if faults or not carried or not manifests else 0


if __name__ == "__main__":
    here = Path(sys.argv[1]) if sys.argv[1:] else Path(__file__).resolve().parents[1]
    sys.exit(main(here.resolve()))
