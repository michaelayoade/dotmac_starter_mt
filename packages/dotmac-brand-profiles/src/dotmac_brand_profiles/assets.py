"""The four public brand addresses: stylesheet, logo, dark logo and icon.

They are open BEFORE sign-in (the login page shows the brand), so every rule
here is a refusal first:

- **No file number, ever.** The host decides the tenant (`request.state.tenant`,
  set by the kernel from the Host header); the file served is the one in that
  tenant's CURRENT brand. The only query value accepted is the version link
  `?v=<digits>`, and it is never used to pick anything: a stale or invented
  version changes only cache headers. Any other query name answers 404.
- **Answer only for the host's own tenant.** No tenant for the host: 404, with
  no body that says why. The one exception is the stylesheet on the exact
  platform host, which answers an empty stylesheet (the shared layout links it);
  that host is supplied by the caller, never read from a request value.
- **Fixed content types.** PNG, JPEG or WebP, chosen from the checked type of
  the stored bytes through a closed table; anything else is 404. SVG can carry
  script and is not in the table. Every answer carries `nosniff` and a policy
  that forbids anything to run.
- **No tenant CSS text.** The stylesheet is produced by `dotmac_ui` from two
  validated colours only. Failing contrast or an unreadable colour answers an
  empty stylesheet, never a half one.
- **Versioned links.** `?v=` equal to the current version is cached for a year
  (a new brand is a new link); any other value must revalidate.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from dotmac_kernel.brand_identity import (
    ICON_PATH,
    LOGO_DARK_PATH,
    LOGO_PATH,
    THEME_PATH,
    BrandScope,
)
from dotmac_kernel.deps import get_db
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from dotmac_brand_profiles.brand_values import project_stylesheet
from dotmac_brand_profiles.ports import BrandFiles
from dotmac_brand_profiles.source import BrandProfilesSource

logger = logging.getLogger(__name__)

#: The only content types an asset is ever sent as. Keyed by the CHECKED type of
#: the stored bytes; the stored name and the request never choose one.
CONTENT_TYPES: dict[str, str] = {
    "image/png": "image/png",
    "image/jpeg": "image/jpeg",
    "image/webp": "image/webp",
}

#: address -> the brand field that holds its file reference.
ASSET_SLOTS: dict[str, str] = {
    LOGO_PATH: "logo",
    LOGO_DARK_PATH: "logo_dark",
    ICON_PATH: "icon",
}

#: The four addresses; the assembly opts in to these, path by path.
PUBLIC_PATHS: frozenset[str] = frozenset({THEME_PATH, *ASSET_SLOTS})

_EMPTY_STYLESHEET = "/* brand colours unavailable; package defaults apply */\n"
_VERSION = re.compile(r"^[0-9]{1,20}$")
_FOREVER = "public, max-age=31536000, immutable"
_REVALIDATE = "public, max-age=0, must-revalidate"
SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-site",
    "Vary": "Host",
}


@dataclass(frozen=True, slots=True)
class BrandAssetBinding:
    """What serving a logo needs from the file store: the store (shape
    `BrandFiles`) and how to make ITS tenant scope for a tenant id."""

    files: BrandFiles
    scope_for: Callable[[UUID], Any]
    #: Ends the read transaction between the database step and the storage step
    #: of a checked read. REQUIRED: the app supplies it (this module never commits
    #: or rolls back), so a connection is never held open during storage reads.
    release: Callable[[Session], None]


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not Found")


def _checked_version(request: Request) -> str | None:
    """The `?v=` value, or refuse the request. No other query name is allowed."""
    query = request.query_params
    if any(name != "v" for name in query):
        raise _not_found()
    values = query.getlist("v")
    if len(values) > 1 or (values and not _VERSION.fullmatch(values[0])):
        raise _not_found()
    return values[0] if values else None


_SHORT = "public, max-age=300"


def _cache_control(asked: str | None, current: int) -> str:
    """A year only for a link that names the CURRENT saved version. The product
    default (version 0) names no saved change, so it is cached briefly."""
    if current == 0:
        return _SHORT
    return _FOREVER if asked is not None and asked == str(current) else _REVALIDATE


def _etag_matches(request: Request, etag: str) -> bool:
    header = request.headers.get("if-none-match")
    if not header:
        return False
    wanted = etag.removeprefix("W/")
    return any(
        part.strip() == "*" or part.strip().removeprefix("W/") == wanted
        for part in header.split(",")
    )


def _not_modified(etag: str, cache_control: str) -> Response:
    return Response(
        status_code=304,
        headers={**SAFE_HEADERS, "Cache-Control": cache_control, "ETag": etag},
    )


def build_public_router(
    source: BrandProfilesSource | None = None,
    *,
    binding: BrandAssetBinding | None = None,
    platform_host: Callable[[], str | None] = lambda: None,
    tenant_scopes: Callable[[Request], tuple[BrandScope, ...]] = lambda _r: (),
) -> APIRouter:
    """The router carrying the four addresses.

    With no ``source`` (the module's own declaration) everything is read from the
    app at request time: ``app.state.brand_source``, the optional
    ``app.state.brand_files`` binding and the platform root host from the kernel
    settings. The explicit form is for tests and bare apps.

    ``platform_host`` answers the exact platform host (or ``None``): only there
    may the stylesheet answer without a tenant. ``tenant_scopes`` lets an app
    name the portal's narrower scopes (a reseller portal); by default the tenant's
    own brand is served, and a request value never adds a scope.
    """
    router = APIRouter(tags=["branding"])
    from_state = source is None

    def source_of(request: Request) -> BrandProfilesSource:
        found = source if source is not None else request.app.state.brand_source
        return found  # type: ignore[no-any-return]

    def binding_of(request: Request) -> BrandAssetBinding | None:
        if not from_state:
            return binding
        return getattr(request.app.state, "brand_files", None)

    def tenant_id_of(request: Request) -> UUID | None:
        tenant = getattr(request.state, "tenant", None)
        found = getattr(tenant, "id", None)
        return found if isinstance(found, UUID) else None

    def is_platform_host(request: Request) -> bool:
        if from_state:
            from dotmac_kernel.config import settings

            root = settings.platform_root_domain
        else:
            root = platform_host()
        host = (request.headers.get("host") or "").split(":", 1)[0].lower()
        return bool(root) and host == root.lower().lstrip(".")

    @router.api_route(THEME_PATH, methods=["GET", "HEAD"])
    def stylesheet(request: Request, db: Session = Depends(get_db)) -> Response:
        asked = _checked_version(request)  # refuses any other query
        tenant_id = tenant_id_of(request)
        if tenant_id is None:
            if not is_platform_host(request):
                raise _not_found()
            return _head(
                request, _css(_EMPTY_STYLESHEET, _REVALIDATE, '"0-theme-platform"')
            )
        css = _EMPTY_STYLESHEET
        try:
            brand = source_of(request).resolve(db, tenant_id, tenant_scopes(request))
        except Exception as error:  # an unreadable brand must never break a page
            logger.error("brand unreadable error_type=%s", type(error).__name__)
            return _head(request, _css(css, _REVALIDATE, '"0-theme-unreadable"'))
        # A year only when the address names the saved version (as logos do); the
        # unversioned product default (version 0) is cached briefly, because its
        # text can change with a deploy.
        control = _cache_control(asked, brand.version)
        try:
            if brand.primary_color:
                made = project_stylesheet(brand.primary_color, brand.accent_color)
                css = made.css if made.readable else _EMPTY_STYLESHEET
        except Exception as error:  # a bad colour must never break a page
            logger.error("brand stylesheet failed error_type=%s", type(error).__name__)
        # The tag is the text's own hash: the product default (version 0) can
        # change with a deploy without any saved version changing.
        etag = f'"theme-{hashlib.sha256(css.encode()).hexdigest()[:16]}"'
        if _etag_matches(request, etag):
            return _not_modified(etag, control)
        return _head(request, _css(css, control, etag))

    def asset(slot: str) -> Callable[..., Response]:
        def serve(request: Request, db: Session = Depends(get_db)) -> Response:
            asked = _checked_version(request)
            tenant_id = tenant_id_of(request)
            binding = binding_of(request)
            if tenant_id is None or binding is None:
                raise _not_found()
            try:
                brand = source_of(request).resolve(
                    db, tenant_id, tenant_scopes(request)
                )
            except Exception as error:
                logger.error("brand unreadable error_type=%s", type(error).__name__)
                raise _not_found() from None
            reference = getattr(brand, slot)
            if not reference or brand.source_of(slot) == "product":
                raise _not_found()
            # A file is never rewritten under its reference, so the reference says
            # which bytes these are; the row's save counter does not.
            made_of = hashlib.sha256(str(reference).encode()).hexdigest()[:16]
            etag = f'"{made_of}-{slot}"'
            control = _cache_control(asked, brand.version)
            if _etag_matches(request, etag):
                return _not_modified(etag, control)  # no file read at all
            scope = binding.scope_for(tenant_id)
            try:
                target = binding.files.read_target(db, scope=scope, file_ref=reference)
                binding.release(db)  # storage runs outside the database step
                verified = binding.files.read_checked(scope=scope, target=target)
            except Exception as error:
                # Not found, foreign, purged, mismatched: all the same answer.
                logger.warning(
                    "brand asset unavailable slot=%s error_type=%s",
                    slot,
                    type(error).__name__,
                )
                raise _not_found() from None
            media_type = CONTENT_TYPES.get(str(verified.media_type).lower())
            if media_type is None:
                raise _not_found()
            return _head(
                request,
                Response(
                    content=verified.content,
                    media_type=media_type,
                    headers={
                        **SAFE_HEADERS,
                        "Cache-Control": control,
                        "ETag": etag,
                    },
                ),
            )

        serve.__name__ = f"brand_{slot}"
        return serve

    for path, slot in ASSET_SLOTS.items():
        router.add_api_route(
            path, asset(slot), methods=["GET", "HEAD"], name=f"brand_{slot}"
        )
    return router


def _head(request: Request, response: Response) -> Response:
    """HEAD: the same status and headers (content length of the real body), no body."""
    if request.method != "HEAD":
        return response
    headers = {
        k: v for k, v in response.headers.items() if k.lower() != "content-length"
    }
    headers["Content-Length"] = str(len(response.body))
    return Response(
        content=b"",
        status_code=response.status_code,
        media_type=response.media_type,
        headers=headers,
    )


def _css(body: str, cache_control: str, etag: str) -> Response:
    return Response(
        content=body,
        media_type="text/css",
        headers={
            **SAFE_HEADERS,
            "Cache-Control": cache_control,
            "ETag": etag,
        },
    )


__all__ = [
    "ASSET_SLOTS",
    "CONTENT_TYPES",
    "PUBLIC_PATHS",
    "BrandAssetBinding",
    "build_public_router",
]
