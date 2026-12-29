"""The staff application with invoicing added: configuration FC01 over `app.staff`.

What a company adds to its staff application to invoice its own customers, and
nothing else: no Money Flows, no Payments, no Accounting. ``assembly`` is what
``staff_invoicing.ini`` migrates; ``main()`` serves it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from dotmac_billing.papers import module_with_papers as billing
from dotmac_customers.legal import PUBLIC_PATHS as CUSTOMER_PATHS
from dotmac_customers.manifest import module as customers
from dotmac_document_rendering.manifest import module as document_rendering
from dotmac_imports.manifest import module as imports
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_tax.manifest import module as tax
from dotmac_template_studio.manifest import module as template_studio

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from app.staff.assembly import assembly as staff

# Billing needs Imports
_ADDED = (billing, customers, document_rendering, imports, tax, template_studio)
_CODES = {one.code for one in (*staff.modules, *_ADDED)} | {"kernel"}

assembly = replace(
    staff,
    name="dotmac_staff_invoicing",
    modules=[*staff.modules, *_ADDED],
    public_route_paths=staff.public_route_paths | CUSTOMER_PATHS,
    module_planes=(
        *staff.module_planes,
        ModulePlaneSelection(module="billing", planes=(ModulePlane.TENANT,)),
    ),
    # the reference application's answers, for the lineages composed here
    prerequisite_bindings=tuple(
        binding
        for binding in ASSEMBLY_PREREQUISITE_BINDINGS
        if binding.provider_owner in _CODES
    ),
    migration_config=Path(__file__).with_name("staff_invoicing.ini"),
)


def main() -> Any:
    """The application, built as `app.staff.main` builds its own."""
    from dotmac_kernel import create_app
    from dotmac_kernel.module_choice import compose
    from dotmac_staff_workspace.install import install_workspace

    app = compose(assembly, create_app)
    install_workspace(app)
    return app


__all__ = ["assembly", "main"]
