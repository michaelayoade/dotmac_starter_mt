"""Map files served by the app itself.

Each web facet gets ``<facet prefix>/maps/<name>.pmtiles`` behind that facet's
own sign-in; a facet without one serves it to anybody, as its pages are.
Only ``*.pmtiles`` files directly inside the platform's folder of map files are
served, with range requests and revalidation.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Final

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.map_settings import stored_map_directory
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import (
    BrowserSecurityPlane,
    WebSurfaceRegistry,
    qualified_route_name,
)

MAX_AGE_SECONDS: Final[int] = 3600
_NAME: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.pmtiles")


def find_map_file(directory: str, name: str) -> Path | None:
    """The file, or None for anything that is not a map file in that folder."""
    if not _NAME.fullmatch(name) or not os.path.isabs(directory):
        return None
    try:
        root = Path(directory).resolve(strict=True)
        path = (root / name).resolve(strict=True)
    except OSError:
        return None
    # A link that leads out of the folder is refused.
    if path.parent != root or not path.is_file():
        return None
    return path


def map_file_response(
    request: Request, directory: str, name: str, *, public: bool
) -> Response:
    path = find_map_file(directory, name)
    if path is None:
        raise HTTPException(status_code=404, detail="Map file not found")
    response = FileResponse(
        path, media_type="application/octet-stream", stat_result=path.stat()
    )
    scope = "public" if public else "private"
    response.headers["Cache-Control"] = f"{scope}, max-age={MAX_AGE_SECONDS}"
    etag = response.headers["etag"]
    seen = request.headers.get("if-none-match", "")
    if etag in [value.strip() for value in seen.split(",")]:
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": response.headers["Cache-Control"]},
        )
    return response


def _endpoint(public: bool):
    def map_file(
        name: str, request: Request, db: Session = Depends(get_db)
    ) -> Response:
        return map_file_response(request, stored_map_directory(db), name, public=public)

    return map_file


def mount_map_files(app: FastAPI, registry: WebSurfaceRegistry) -> None:
    """One route per tenant facet that has a page mounted."""
    for code in sorted({s.contribution.facet for s in registry.surfaces}):
        facet = registry.facet(code)
        public = facet.authentication_profile is None
        if not public:
            profile = registry.authentication_profile(facet.authentication_profile)
            if profile.security_plane is not BrowserSecurityPlane.TENANT:
                continue
        prefix = "" if facet.url_prefix == "/" else facet.url_prefix
        router = APIRouter()
        router.add_api_route(
            f"{prefix}/maps/{{name}}",
            _endpoint(public),
            methods=["GET", "HEAD"],
            name=qualified_route_name(facet.code, "kernel", "maps", "map_file"),
            dependencies=[Depends(require_tenant if public else require_web_party)],
            include_in_schema=False,
        )
        app.include_router(router)


def map_files_url(request: Request) -> str:
    """Where this page's facet serves map files."""
    name = str(getattr(request.scope.get("route"), "name", ""))
    registry = getattr(request.app.state, "web_surface_registry", None)
    parts = name.split(":")
    prefix = ""
    if registry is not None and len(parts) == 5 and parts[0] == "web":
        prefix = registry.facet(parts[1]).url_prefix.rstrip("/")
    return f"{prefix}/maps"


__all__ = [
    "MAX_AGE_SECONDS",
    "find_map_file",
    "map_file_response",
    "map_files_url",
    "mount_map_files",
]
