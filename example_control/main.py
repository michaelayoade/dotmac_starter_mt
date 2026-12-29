"""The example control plane's web application."""

from __future__ import annotations

from dotmac_kernel.logging import setup_logging

# First: whatever fails while the app is being built is logged redacted.
setup_logging()

from dotmac_kernel import create_app  # noqa: E402
from dotmac_kernel.module_choice import compose  # noqa: E402
from dotmac_staff_workspace.install import install_workspace  # noqa: E402

from example_control.assembly import assembly  # noqa: E402
from example_control.host import install  # noqa: E402
from example_control.licences import install as install_licences  # noqa: E402

app = compose(assembly, create_app)
install()
install_licences()
_pages = getattr(app.state, "web_surface_registry", None)
if _pages and any(surface.owner == "staff_workspace" for surface in _pages.surfaces):
    install_workspace(app)
