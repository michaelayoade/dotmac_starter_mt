"""The small Sub with Accounting added later: `staff_invoicing` and the plain
accounting module, on the same database. Written new, not run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from dotmac_accounting.manifest import module as accounting

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from tests.scenarios import staff_invoicing

_BASE = staff_invoicing.assembly
_MODULES = [*_BASE.modules, accounting]
_CODES = {one.code for one in _MODULES} | {"kernel"}

assembly = replace(
    _BASE,
    name="dotmac_staff_invoicing_books",
    modules=_MODULES,
    prerequisite_bindings=tuple(
        one for one in ASSEMBLY_PREREQUISITE_BINDINGS if one.provider_owner in _CODES
    ),
    migration_config=Path(__file__).with_name("reference_sub_books.ini"),
)


def main() -> Any:
    from dotmac_kernel import create_app
    from dotmac_kernel.module_choice import compose
    from dotmac_staff_workspace.install import install_workspace

    app = compose(assembly, create_app)
    install_workspace(app)
    return app


__all__ = ["assembly", "main"]
