"""Staff workspace routes: landing, Quick View and search.

Thin: the decisions are in ``service``. Every route needs ``staff_workspace.access``.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_staff_workspace import service
from dotmac_staff_workspace.config import MAX_QUERY_LENGTH
from dotmac_staff_workspace.install import InstalledWorkspace, menu_for

ACCESS = "staff_workspace.access"
router = APIRouter(tags=["web"])

_PKG_DIR = Path(__file__).resolve().parent
_NS = "staff_workspace/"
#: Sent on every Quick View answer, so a record is never kept by a cache.
NO_STORE = {"Cache-Control": "private, no-store", "Vary": "HX-Request"}
NOT_AVAILABLE = b"Not available"


def template_dir() -> Path:
    return _PKG_DIR / "templates"


def not_available() -> Response:
    """The one answer for missing, malformed, unknown and not permitted."""
    return Response(
        NOT_AVAILABLE,
        status_code=404,
        media_type="text/plain; charset=utf-8",
        headers=dict(NO_STORE),
    )


def _installed(request: Request) -> InstalledWorkspace:
    return request.app.state.staff_workspace


@router.get("/", name="home", response_class=HTMLResponse)
def home(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> HTMLResponse:
    from dotmac_staff_workspace.home_routes import figure_words, home_slots

    return render(
        request,
        _NS + "home.html",
        {
            "menu": menu_for(request),
            "slots": home_slots(request, db, tenant, party),
            "words": figure_words(),
        },
    )


@router.get("/peek/{kind}/{record_id:path}", name="peek", response_model=None)
def peek(
    request: Request,
    kind: str,
    record_id: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    from dotmac_staff_workspace import record_routes

    config = _installed(request).config
    holds = service.holds_for(db, tenant, party)
    if record_routes.is_declared(request, kind):
        # a declared record: its preview is drawn from its declaration
        found = record_routes.declared_preview(
            request, db, tenant, party, kind, record_id
        )
        if found is None:
            return not_available()
        href, preview = found
        if not request.headers.get("HX-Request"):
            return RedirectResponse(href, status_code=303, headers=dict(NO_STORE))
        response = render(
            request,
            _NS + "_peek.html",
            {
                "preview": preview,
                "record_href": href,
                "links": service.entity_links(config, preview, holds),
                "actions": record_routes.preview_actions(
                    request, db, tenant, party, kind, record_id
                ),
            },
        )
        response.headers.update(NO_STORE)
        return response
    target = service.peek_target(config, kind, record_id, holds)
    if target is None:
        return not_available()
    href, record = target
    if not request.headers.get("HX-Request"):
        return RedirectResponse(href, status_code=303, headers=dict(NO_STORE))
    preview = service.load_preview(config, db, kind, record, party, holds)
    if preview is None:
        return not_available()
    response = render(
        request,
        _NS + "_peek.html",
        {
            "preview": preview,
            "record_href": href,
            "links": service.entity_links(config, preview, holds),
        },
    )
    response.headers.update(NO_STORE)
    return response


@router.get("/search", name="search", response_class=HTMLResponse)
def search(
    request: Request,
    q: str = Query(default="", max_length=1000),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> HTMLResponse:
    config = _installed(request).config
    term = " ".join(q.split())[:MAX_QUERY_LENGTH]
    groups = service.run_search(
        config, db, term, party, service.holds_for(db, tenant, party)
    )
    return render(
        request,
        _NS + "search.html",
        {"menu": menu_for(request), "q": term, "groups": groups},
    )
