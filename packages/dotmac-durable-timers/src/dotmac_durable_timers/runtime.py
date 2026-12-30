"""Request-time seams for the staff surface: the one clock read and the catalogue.

``utc_now`` is the module's single ambient clock read (everything else takes an
instant as an argument), kept in this file so the architecture canary can
allow exactly it.  It is a FastAPI dependency so a test can override it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_kernel.planes import ModulePlane, installed_module_plane_selections
from fastapi import Request

from dotmac_durable_timers.jobs import JobCatalogue, JobEntry


def utc_now() -> datetime:
    return datetime.now(UTC)


def _catalogue(request: Request, plane: ModulePlane) -> JobCatalogue:
    """The enabled jobs of one plane of the running app, built once per app."""
    name = f"durable_timers_catalogue_{plane.value}"
    cached = getattr(request.app.state, name, None)
    if isinstance(cached, JobCatalogue):
        return cached
    registry = request.app.state.module_registry
    disabled = {e.code for e in request.app.state.module_inventory if not e.enabled}
    catalogue = JobCatalogue(
        JobEntry(code, spec)
        for code, spec in registry.jobs(
            disabled, module_planes=installed_module_plane_selections() or None
        )
        if spec.plane == plane
    )
    setattr(request.app.state, name, catalogue)
    return catalogue


def request_catalogue(request: Request) -> JobCatalogue:
    """The organisation jobs."""
    return _catalogue(request, ModulePlane.TENANT)


def request_platform_catalogue(request: Request) -> JobCatalogue:
    """The platform's own jobs."""
    return _catalogue(request, ModulePlane.PLATFORM)


__all__ = ["request_catalogue", "request_platform_catalogue", "utc_now"]
