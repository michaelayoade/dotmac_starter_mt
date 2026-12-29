"""The "stop these messages" link of a campaign e-mail and its page.

The code after ``#`` reaches no log. It is sealed with the app's key to one
recipient, so it cannot be made up and names no address. Opening the page changes
nothing: only the button does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import jinja2
from dotmac_kernel import settings_crypto
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    public_page_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_ui.components import template_dir
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_campaigns import service
from dotmac_campaigns.contracts import UnsubscribeRequest, fingerprint
from dotmac_campaigns.models import CampaignRecipient

_PATH = "/campaign-mail"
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
#: (tries, seconds) per address.
_PER_ADDRESS = (60, 900)


def _place(tenant_id: UUID, recipient_id: UUID) -> settings_crypto.SettingPlace:
    return settings_crypto.SettingPlace(
        tenant_id, "record", recipient_id, "campaign_recipients", "unsubscribe"
    )


def link(db: Session, tenant_id: UUID, recipient_id: UUID) -> str:
    """Refuses without the application's address: a marketing e-mail never
    leaves without a way to stop it."""
    base = app_address(db, tenant_id)
    if not base:
        raise service.Refused(ADDRESS_NOT_SET.default)
    sealed = settings_crypto.encrypt_value(
        "unsubscribe", place=_place(tenant_id, recipient_id)
    )
    return f"{base}{_PATH}#{recipient_id}.{sealed}"


def recipient_of(db: Session, tenant_id: UUID, code: str) -> CampaignRecipient | None:
    head, _, sealed = code.partition(".")
    try:
        recipient_id = UUID(head)
        opened = settings_crypto.decrypt_value(
            sealed, place=_place(tenant_id, recipient_id)
        )
    except (ValueError, RuntimeError):
        return None
    if opened != "unsubscribe":
        return None
    row = db.get(CampaignRecipient, recipient_id)
    if row is None or row.tenant_id != tenant_id or row.address is None:
        return None
    return row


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
    text = environment.get_template("campaigns/stop.html").render(
        csrf_token=getattr(request.state, "csrf_token", ""), base=_PATH, **values
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


def _limited(request: Request) -> Response | None:
    try:
        over = public_page_over_limit(
            request, "campaign_mail", (("address:{address}", *_PER_ADDRESS),)
        )
    except AccountAttemptUnavailable:
        # nobody is kept from unsubscribing: the open page's own count in the
        # process still holds (`open_pages`, uncounted="allow")
        return None
    if over:
        return _page(request, 429, state="told", title="Try again later.")
    return None


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix=_PATH, include_in_schema=False, dependencies=[Depends(require_csrf)]
)


@router.get("", response_model=None)
def landing(request: Request) -> Response:
    return _page(request, state="open", title="Our messages")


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
    if recipient_of(db, tenant.id, code) is None:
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
    row = recipient_of(db, tenant.id, code)
    if row is None or row.address is None:
        return _page(request, 404, state="told", title=_GONE)
    now = datetime.now(UTC)
    service.request_unsubscribe(
        db,
        tenant_id=tenant.id,
        command=UnsubscribeRequest(
            channel=row.channel,
            address=row.address,
            source_owner="campaigns.page",
            # one request for each recipient, however often pressed
            source_event_id=str(row.id),
            source_fingerprint=fingerprint([str(row.id)]),
            requested_at=row.created_at,
            campaign_id=row.campaign_id,
            recipient_id=row.id,
        ),
        idempotency_expires_at=now + timedelta(days=30),
    )
    return _page(request, state="told", title="You will not get these any more.")


__all__ = ["link", "recipient_of", "router"]
