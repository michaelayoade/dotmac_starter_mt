"""What an application says of itself: a list and labels."""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.modules import AnyManifest
from dotmac_kernel.prerequisites import PrerequisiteBinding

from app.frame.listed import ROOT, applications


@dataclass(frozen=True, slots=True)
class Block:
    """Modules that come together, each in the form the application wants.

    A link between two modules starts by itself when both are listed, so it is
    never listed. A module leaves an installed application's list only after
    ``python -m dotmac_kernel.removal`` ran with the version that still has it;
    otherwise the upgrade and the start refuse.
    """

    name: str
    modules: tuple[AnyManifest, ...]
    #: Codes of the standard rights pack that work with these modules. Nobody is
    #: given one here: an administrator does that on the page Rights pack.
    roles: tuple[str, ...] = ()
    #: Which revision of these modules supplies a promise another module asks
    #: for. A line is never changed once a revision that uses it is released:
    #: databases that hold the revision would skip what the new provider adds.
    promises: tuple[PrerequisiteBinding, ...] = ()


@dataclass(frozen=True, slots=True)
class Application:
    #: The folder's module path: ``app.erp``.
    package: str
    #: For ever: databases, key files and the history record it.
    name: str
    #: What people see until the company gives its own name. A label.
    title: str
    blocks: tuple[Block, ...]
    #: Starting values of settings that differ from the modules' own.
    setting_defaults: Mapping[str, object] = field(default_factory=dict)
    #: Folders of ``packages/`` the image adds: connectors a person may switch on.
    connectors: tuple[str, ...] = ()
    #: Names the data of this application in every backup, for ever. Empty: it
    #: has no image.
    backup_line: str = ""
    #: Whether ``DISABLED_FEATURES`` in the server's file switches a module off.
    #: That passes the guards of the page Modules, so an application whose
    #: modules hold money or open work leaves this out.
    reads_disabled_features: bool = False

    @property
    def folder(self) -> Path:
        return ROOT.joinpath(*self.package.split("."))

    @property
    def assembly(self) -> str:
        """As a server's command names it."""
        return f"{self.package}.assembly:assembly"

    def modules(self) -> list[AnyManifest]:
        return [module for block in self.blocks for module in block.modules]


def application_of(package: str) -> Application:
    """The application in the folder ``package`` (``app.erp``)."""
    found = importlib.import_module(f"{package}.application").APPLICATION
    if not isinstance(found, Application) or found.package != package:
        raise LookupError(f"{package}.application says no application of that name")
    return found


def assembly_in(package: str) -> ProductAssemblySpec:
    """The assembly that ``<package>/assembly.py`` composes."""
    found = importlib.import_module(f"{package}.assembly").assembly
    if not isinstance(found, ProductAssemblySpec):
        raise TypeError(f"{package}.assembly holds no assembly")
    return found


__all__ = [
    "ROOT",
    "Application",
    "Block",
    "application_of",
    "applications",
    "assembly_in",
]
