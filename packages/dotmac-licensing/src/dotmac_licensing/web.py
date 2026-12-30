"""The operator's licence pages. Nothing here signs: a press writes a request
for the signer."""

from __future__ import annotations

import base64
import json
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Annotated, Any, Final
from uuid import UUID

from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.facet_principal import require_facet_principal
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.templating import render
from dotmac_kernel.web_surfaces import (
    BrowserSecurityPlane,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_licensing import facts, requests, service, settings, signer
from dotmac_licensing.host import licensing_host

router = APIRouter(tags=["licensing-web"])
Db = Annotated[Session, Depends(get_platform_db)]
Field = Annotated[str, Form()]
BASE: Final = "/platform/licences"


def _actor(request: Request) -> str:
    principal = require_facet_principal(request, plane=BrowserSecurityPlane.PLATFORM)
    return f"platform-admin:{principal.subject_id}"


def _page(request: Request, db: Session, error: str = "") -> HTMLResponse:
    grants = licensing_host().grants
    said = str(resolve(db, settings.PUBLIC_KEY, tenant_id=None) or "")
    public = base64.b64decode(said) if said else b""
    return render(
        request,
        "licensing/licences.html",
        {
            "licences": service.list_licences(db, facts.LicenceFilter()).licences,
            "requests": requests.recent(db),
            "choices": [] if grants is None else grants.choices(db),
            "key_id": signer.key_id_of(public) if public else "",
            "public_key": signer.public_text(public) if public else "",
            "error": error,
        },
        status_code=409 if error else 200,
    )


def _ask(request: Request, db: Session, work: Any) -> Response:
    try:
        with db.begin_nested():
            work()
    except ValueError as refused:
        return _page(request, db, str(refused))
    return RedirectResponse(BASE, status_code=303)


def _moment(day: str, end: bool) -> str | None:
    if not day:
        return None
    moment = time(23, 59, 59) if end else time(0, 0)
    return datetime.combine(date.fromisoformat(day), moment, UTC).isoformat()


@router.get("/licences", response_class=HTMLResponse, name="licences")
def licences(request: Request, db: Db) -> HTMLResponse:
    return _page(request, db)


@router.post("/licences", name="issue_licence")
def issue(
    request: Request,
    db: Db,
    allocation: Field,
    valid_from: Annotated[str, Form()] = "",
    valid_until: Annotated[str, Form()] = "",
    grace_days: Annotated[str, Form()] = "0",
    deployment_ref: Annotated[str, Form()] = "",
) -> Response:
    def work() -> None:
        requests.request_issue(
            db,
            allocation_ref=allocation,
            terms={
                "valid_from": _moment(valid_from, end=False),
                "valid_until": _moment(valid_until, end=True),
                "grace_days": int(grace_days or 0),
                "deployment_ref": deployment_ref.strip() or None,
            },
            requested_by=_actor(request),
        )

    return _ask(request, db, work)


@router.post("/licences/{licence_id}/revoke", name="revoke_licence")
def revoke(
    request: Request, db: Db, licence_id: UUID, reason: Field, name: Field
) -> Response:
    def work() -> None:
        view = service.licence_view(db, licence_id)
        if view is None or name.strip() != view.subject_ref:
            raise ValueError("Type the customer's reference to withdraw the licence.")
        requests.request_revoke(
            db, licence_id=licence_id, reason=reason, requested_by=_actor(request)
        )

    return _ask(request, db, work)


@router.get("/licences/{licence_id}/file", name="licence_file")
def licence_file(db: Db, licence_id: UUID) -> Response:
    """The signed licence, to hand to the installation."""
    current = service.current_issuance(db, licence_id)
    if current is None:
        raise HTTPException(status_code=404)
    return Response(
        json.dumps(current.envelope),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="licence-{licence_id}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/licences-withdrawn", name="withdrawn_licences")
def withdrawn(db: Db) -> Response:
    """The signed list of withdrawn licences, to hand to installations."""
    found = service.latest_revocation_list(db)
    if found is None:
        raise HTTPException(status_code=404)
    return Response(
        json.dumps(found.envelope),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="withdrawn-licences.json"',
            "Cache-Control": "no-store",
        },
    )


_TITLE: Final = LocalizedText("licensing.nav.licences", "Licences")
LICENSING_SURFACE: Final = WebSurfaceContribution(
    code="licences",
    facet="platform_admin",
    routers=(router,),
    pages=(WebPage("licences", _TITLE),),
    navigation=(
        WebNavItem(
            code="licensing.licences",
            region="primary",
            label=None,
            route_name="licences",
            order=60,
        ),
    ),
    templates=TemplatePackage(
        namespace="licensing", root=Path(__file__).resolve().parent / "templates"
    ),
    supported_ui_contract_versions=frozenset({1}),
)
