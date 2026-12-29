"""An application's web program: ``app = web_program("app.erp")`` in its main."""

from __future__ import annotations

from dotmac_kernel.logging import setup_logging
from fastapi import FastAPI


def web_program(package: str) -> FastAPI:
    # First: whatever fails while the app is being built is logged redacted.
    setup_logging()
    from dotmac_kernel import create_app
    from dotmac_kernel.booking import require_ledger
    from dotmac_kernel.module_choice import compose
    from dotmac_kernel.record_actions import wired_commands
    from dotmac_staff_workspace.install import install_workspace

    from app.frame.application import assembly_in

    app = compose(assembly_in(package), create_app)
    # An action that books may not be served without a ledger to book in.
    require_ledger(wired_commands())
    # The menu is what the composed modules declare. An API-only run has no pages.
    pages = getattr(app.state, "web_surface_registry", None)
    if pages and any(one.owner == "staff_workspace" for one in pages.surfaces):
        install_workspace(app)
    return app


__all__ = ["web_program"]
