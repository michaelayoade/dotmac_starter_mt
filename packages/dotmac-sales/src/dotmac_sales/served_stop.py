"""The stop link of "tell me when you serve this place".

The code after ``#`` reaches no log. It is sealed with the app's key to one
lead, so it cannot be made up and names nobody. Opening the page changes
nothing: only the button does."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import jinja2
from dotmac_kernel import settings_crypto
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    public_page_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.page_addresses import app_address
from dotmac_ui.components import template_dir
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_sales.models import Lead

PATH = "/served-notice"
_HERE = Path(__file__).resolve().parent
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
_GONE = "This link does not work. Reply to the message to stop them."
_SCRIPT = (
    "(function(){var f=document.getElementById('opening');"
    "var c=location.hash.slice(1);if(!f||!c){return;}"
    "history.replaceState(null,'',location.pathname);"
    "f.elements.code.value=c;f.submit();})();"
)


def _place(tenant_id: UUID, lead_id: UUID) -> settings_crypto.SettingPlace:
    return settings_crypto.SettingPlace(
        tenant_id, "record", lead_id, "leads", "served_notice"
    )


def link(db: Session, tenant_id: UUID, lead_id: UUID) -> str | None:
    """None without the application's address: nothing is sent that cannot be
    stopped."""
    base = app_address(db, tenant_id)
    if not base:
        return None
    sealed = settings_crypto.encrypt_value("stop", place=_place(tenant_id, lead_id))
    return f"{base}{PATH}#{lead_id}.{sealed}"


def _lead_of(db: Session, tenant_id: UUID, code: str) -> Lead | None:
    head, _, sealed = code.partition(".")
    try:
        lead_id = UUID(head)
        opened = settings_crypto.decrypt_value(sealed, place=_place(tenant_id, lead_id))
    except (ValueError, RuntimeError):
        return None
    if opened != "stop":
        return None
    row = db.get(Lead, lead_id)
    return None if row is None or row.tenant_id != tenant_id else row


def forget(db: Session, lead: Lead, why: str) -> None:
    """The ask is deleted; that there was one stays in the history."""
    lead.tell_when_served_at = None
    lead.tell_when_served_words = None
    lead.tell_when_served_told_at = None
    write_audit_event(
        db,
        tenant_id=lead.tenant_id,
        actor_type="system",
        actor_id="sales.public",
        action="sales.lead.tell_when_served_ended",
        entity_type="lead",
        entity_id=str(lead.id),
        details={"why": why},
    )
    db.flush()


def _page(request: Request, status: int = 200, **values: Any) -> HTMLResponse:
    environment = jinja2.Environment(
        loader=jinja2.ChoiceLoader(
            [
                jinja2.FileSystemLoader(_HERE / "templates"),
                jinja2.FileSystemLoader(template_dir()),
            ]
        ),
        autoescape=True,
    )
    text = environment.get_template("sales/served_stop.html").render(
        csrf_token=getattr(request.state, "csrf_token", ""), base=PATH, **values
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


def _limited(request: Request) -> Response | None:
    try:
        over = public_page_over_limit(
            request, "served_notice", (("address:{address}", 60, 900),)
        )
    except AccountAttemptUnavailable:
        # nobody is kept from stopping: the open page's own count still holds
        return None
    if over:
        return _page(request, 429, state="told", title="Try again later.")
    return None


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix=PATH, include_in_schema=False, dependencies=[Depends(require_csrf)]
)


@router.get("", response_model=None)
def landing(request: Request) -> Response:
    return _page(request, state="open", title="Our message")


@router.get("/page.js", response_model=None)
def script() -> Response:
    return Response(_SCRIPT, media_type="text/javascript", headers=_HEADERS)


@router.post("/open", response_model=None)
def opened(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:600]
    if refused := _limited(request):
        return refused
    if _lead_of(db, tenant.id, code) is None:
        return _page(request, 404, state="told", title=_GONE)
    return _page(request, state="asking", title="Stop these messages?", code=code)


@router.post("/stop", response_model=None)
def stop(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:600]
    if refused := _limited(request):
        return refused
    lead = _lead_of(db, tenant.id, code)
    if lead is None:
        return _page(request, 404, state="told", title=_GONE)
    if lead.tell_when_served_at is not None:
        forget(db, lead, "stopped by the person")
    return _page(request, state="told", title="You will not be told.")


__all__ = ["PATH", "forget", "link", "router"]
