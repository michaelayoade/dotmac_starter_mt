"""The ERP's web program (``app.erp.main:app``)."""

from __future__ import annotations

from dotmac_kernel.logging import setup_logging

# First: whatever fails while the app is being built is logged redacted.
setup_logging()

from dotmac_kernel import create_app  # noqa: E402
from dotmac_kernel.booking import require_ledger  # noqa: E402
from dotmac_kernel.module_choice import compose  # noqa: E402
from dotmac_kernel.record_actions import wired_commands  # noqa: E402
from dotmac_staff_workspace.install import install_workspace  # noqa: E402

from app.erp.assembly import assembly  # noqa: E402

app = compose(assembly, create_app)
# An action that books may not be served without a ledger to book in.
require_ledger(wired_commands())
# The menu is what the composed modules declare. An API-only run has no pages.
_pages = getattr(app.state, "web_surface_registry", None)
if _pages and any(surface.owner == "staff_workspace" for surface in _pages.surfaces):
    install_workspace(app)
