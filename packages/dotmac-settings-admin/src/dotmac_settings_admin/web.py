"""Settings-admin's facet-relative staff surface (module contract 2).

Held to the same rules as any assembly `web.py`: thin wrapper (no query here,
all of it lives in `service`/`transfer`), `render()` for every HTML response,
both CSRF transports on every mutation (htmx header + hidden `csrf_token`),
"re-render at 200, don't redirect" on a validation failure.

**One generic renderer.** Every declared setting domain is editable here with no
per-module code. A module that needs a bespoke screen ships its own surface with
navigation in the `settings` region; it does not fork this one.

**Secrets.** A secret-typed value is never rendered, echoed, exported or logged:
the pages say only `set` or `unset`, by name, and the edit form is write-only.

Templates are PACKAGE DATA under this package's `templates/`, composed through
the manifest's `TemplatePackage(namespace="settings_admin")`; render names begin
`settings_admin/`.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
)
from dotmac_kernel.flags import active_flags
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import qualified_route_name, surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_settings_admin import service, transfer, workspace
from dotmac_settings_admin.access import access_from
from dotmac_settings_admin.router import APPROVE, MANAGE, READ, actor_from, may_approve
from dotmac_settings_admin.workspace_web import _proposals, frame_context, named_plan


async def _bind_pages(request: Request) -> None:
    """Tell the write path which pages are declared for this request, so a
    `system` or condition-off field is refused whatever road writes it."""
    workspace.bind(getattr(request.app.state, "settings_page_registry", None))


router = APIRouter(
    prefix="/settings", tags=["web"], dependencies=[Depends(_bind_pages)]
)

_PKG_DIR = Path(__file__).resolve().parent
_T = "settings_admin/admin/settings_admin/"
_ERRORS = (BadRequestError, ConflictError, ForbiddenError)


def template_dir() -> Path:
    """This package's namespaced Jinja root, resolved by package path."""
    return _PKG_DIR / "templates"


def _redirect(request: Request, route: str, **params: object) -> RedirectResponse:
    url = surface_path(request, route, **params)
    response = RedirectResponse(url=url, status_code=303)
    response.headers["HX-Redirect"] = url
    return response


def _page(
    request: Request, name: str, context: dict[str, object], status: int = 200
) -> HTMLResponse:
    context = {"active_nav": "settings", **context}
    return render(request, _T + name, context, status_code=status)


async def _read_form(request: Request) -> FormData:
    """Read the form in a dependency so the handler itself can be a plain `def`
    (run in a worker thread) and never block the event loop on database work."""
    return await request.form()


# ── The old one-setting-at-a-time pages: one way to change a setting now ────
# Every old address that was a GET answers with a redirect to the page that now
# holds the setting; the old write routes are gone (the page saves).


def _to_page(request: Request, area: str, key: str | None = None) -> RedirectResponse:
    registry = getattr(request.app.state, "settings_page_registry", None)
    if registry is not None:
        for page in registry.pages():
            for f in page.fields:
                if f.area == area and (key is None or f.key == key):
                    if key is None:
                        return _redirect(request, "page", code=page.code)
                    return _redirect(
                        request,
                        "field_history",
                        code=page.code,
                        index=workspace.field_token(f.area, f.key),
                    )
    return _redirect(request, "index")


@router.get("/domains/{domain}", response_model=None, name="domain")
def domain_page(
    request: Request,
    domain: str,
    party: Party = Depends(require_web_permission(READ)),
) -> RedirectResponse:
    return _to_page(request, domain)


@router.get("/{domain}/{key}/edit", response_model=None, name="edit_form")
def edit_form(
    request: Request,
    domain: str,
    key: str,
    party: Party = Depends(require_web_permission(READ)),
) -> RedirectResponse:
    return _to_page(request, domain)


@router.get("/{domain}/{key}/history", response_model=None, name="history")
def history(
    request: Request,
    domain: str,
    key: str,
    party: Party = Depends(require_web_permission(READ)),
) -> RedirectResponse:
    return _to_page(request, domain, key)


@router.get("/branding", response_model=None, name="branding_form")
def branding_form(
    request: Request,
    party: Party = Depends(require_web_permission(READ)),
) -> RedirectResponse:
    """The old Branding page: the Brand profile's Branding page replaces it. Its
    stored values are not deleted."""
    context = getattr(request.state, "surface_context", None)
    name = qualified_route_name(
        context.facet, "brand_profiles", context.surface, "branding"
    )
    try:
        return RedirectResponse(str(request.url_for(name).path), status_code=303)
    except Exception:
        return _redirect(request, "index")


@router.get("/flags", name="flags")
def flags(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> HTMLResponse:
    # Declared flags and their defaults only: evaluation against tenant overrides
    # goes through a frozen kernel facility this stateless module must not call.
    rows = [{"spec": spec} for spec in active_flags().specs()]
    return _page(
        request,
        "flags.html",
        {"rows": rows, **frame_context(request, db, tenant, party, "flags")},
    )


# ── Export / import ─────────────────────────────────────────────────────────


@router.get("/export", name="export")
def export(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> JSONResponse:
    return JSONResponse(
        transfer.export_settings(
            db, tenant.id, access_from(request, db, tenant, party)
        ),
        headers={"Content-Disposition": 'attachment; filename="settings-export.json"'},
    )


@router.get("/import", name="import_form")
def import_form(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
) -> HTMLResponse:
    return _page(
        request,
        "import.html",
        {
            "plan": None,
            "error": None,
            "form": {},
            **frame_context(request, db, tenant, party, "import_form"),
        },
    )


@router.post("/import", response_model=None, name="import_submit")
def import_submit(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    """Preview when no digest is posted; apply when the digest is posted back."""
    data = request_form
    document = str(data.get("document", ""))
    digest = str(data.get("digest", ""))
    reason = str(data.get("reason", ""))
    plan = None
    try:
        if not digest:
            plan = transfer.plan_import(
                db, tenant.id, document, access_from(request, db, tenant, party)
            )
        else:
            transfer.apply_import(
                db,
                tenant.id,
                actor=actor_from(request, party, db, tenant),
                raw=document,
                reason=reason,
                expected_digest=digest,
                may_approve=may_approve(db, tenant, party),
            )
            return _redirect(request, "index")
    except _ERRORS as exc:
        return _page(
            request,
            "import.html",
            {
                "plan": None,
                "error": str(exc),
                "form": {"document": "", "reason": reason},
                **frame_context(request, db, tenant, party, "import_form"),
            },
        )
    return _page(
        request,
        "import.html",
        {
            "plan": named_plan(request, db, tenant, party, plan),
            "error": None,
            "form": {
                "document": transfer.canonical_document(plan)
                if plan is not None and plan.ok
                else "",
                "reason": reason,
                "keep": bool(plan is not None and plan.ok),
            },
            **frame_context(request, db, tenant, party, "import_form"),
        },
    )


# ── Maker-checker proposals ─────────────────────────────────────────────────


@router.post("/proposals/{proposal_id}/{decision}", response_model=None, name="decide")
def decide(
    request: Request,
    proposal_id: str,
    decision: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(APPROVE)),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    data = request_form
    actor = actor_from(request, party, db, tenant)
    reason = str(data.get("reason", ""))
    try:
        if decision == "approve":
            service.approve_proposal(
                db, tenant.id, actor=actor, proposal_id=proposal_id, reason=reason
            )
        elif decision == "reject":
            service.reject_proposal(
                db, tenant.id, actor=actor, proposal_id=proposal_id, reason=reason
            )
        else:
            raise BadRequestError("Unknown decision.")
    except _ERRORS as exc:
        return _proposals(request, db, tenant, party, notice=str(exc))
    return _redirect(request, "index")
