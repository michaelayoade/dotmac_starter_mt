"""FastAPI app entrypoint for the reference assembly.

Composition moved to the kernel in Task 3A: this module now just builds the
reference `ProductAssemblySpec` (`app/assembly.py`) and hands it to
`dotmac_kernel.create_app`, which does everything that used to live here —
logging, surface globals, lifespan (config validation + feature seeds), the
middleware stack (security headers → observability → tenant resolver →
rate limit → CSRF), error handlers, the `/health` liveness route, the platform
auth surface, the static mount (assembly-over-kernel override), and feature
mounting. See `dotmac_kernel.app_factory.create_app`.
"""

from __future__ import annotations

from dotmac_kernel.logging import setup_logging

# First: whatever fails while the app is being built is logged redacted.
setup_logging()

from dotmac_kernel import create_app  # noqa: E402
from dotmac_kernel.module_choice import compose  # noqa: E402
from dotmac_staff_workspace.install import install_workspace  # noqa: E402

from app import brand_pictures  # noqa: E402
from app.assembly import assembly  # noqa: E402

app = compose(assembly, create_app)
brand_pictures.bind(app)
# The menu is what the composed modules declare. An API-only run has no pages.
_pages = getattr(app.state, "web_surface_registry", None)
if _pages and any(surface.owner == "staff_workspace" for surface in _pages.surfaces):
    install_workspace(app)
