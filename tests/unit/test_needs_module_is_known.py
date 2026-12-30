"""``needs_module`` names a module the owner knows of, else the start refuses."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.modules import ModuleRegistry, ModuleRegistryError


def _owner(needed: str, **known: object) -> SimpleNamespace:
    said = {
        "works_with": (),
        "dependencies": (),
        "tenant_dependencies": (),
        "joins": (),
        "links": (),
        **known,
    }
    action = SimpleNamespace(needs_module=needed)
    return SimpleNamespace(
        code="owner", lists=(SimpleNamespace(actions=(action,)),), records=(), **said
    )


def test_a_misspelt_module_stops_the_start() -> None:
    with pytest.raises(ModuleRegistryError, match="needs_module 'payrol'"):
        ModuleRegistry._check_needed_modules((_owner("payrol"),))


def test_a_module_it_works_with_is_accepted() -> None:
    ModuleRegistry._check_needed_modules((_owner("payroll", works_with=("payroll",)),))
