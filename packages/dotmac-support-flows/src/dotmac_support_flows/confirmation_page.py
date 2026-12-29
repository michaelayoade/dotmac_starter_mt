"""The mail and the page of a confirmation's one-time link.

The code is the part of the link after ``#``, so it reaches no log; the page's
script puts it into a form. Opening answers nothing: only sending does. The
question is drawn by Forms' own template."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import jinja2
from dotmac_forms import FieldType, Question, Section
from dotmac_kernel import rating_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError, DomainError
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    public_page_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_party import (
    held_address,
)
from dotmac_ticketing import TicketActor, confirmation, ticket_sort, tickets_by_id
from dotmac_ticketing.screens.ports import NoAddress, link_road
from dotmac_ui.components import template_dir
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_support_flows.account import account_person

_PATH = "/ticket-answer"
_HERE = Path(__file__).resolve().parent
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
_GONE = "This link does not work. Ask for a new one."
_SCRIPT = (
    "(function(){var f=document.getElementById('opening');"
    "var c=location.hash.slice(1);if(!f||!c){return;}"
    "history.replaceState(null,'',location.pathname);"
    "f.elements.code.value=c;f.submit();})();"
)
#: (tries, seconds) per address, and per code from anywhere.
_PER_ADDRESS = (60, 900)
_PER_CODE = (30, 3600)
_QUESTIONS = (
    Question(
        "outcome",
        "Is it solved?",
        FieldType.SINGLE_CHOICE,
        True,
        (("yes", "Yes"), ("no", "No")),
    ),
    Question("note", "Comment", FieldType.LONG_TEXT, False),
)


def _account_party(db: Session, tenant_id: UUID, account_id: UUID) -> UUID | None:
    """The person of a customer account; none where Customers is not there."""
    return account_person(db, tenant_id, account_id)


def _sort(db: Session, ticket: Any) -> str:
    """What sort of ticket: its category, never its words."""
    name = ticket_sort(db, ticket.tenant_id, ticket.category_id)
    return name if name is not None else "Ticket"


def send_link(
    db: Session,
    tenant_id: UUID,
    ticket_id: UUID,
    token: str,
    expires_at: datetime,
) -> None:
    """Bound into ticketing's screens: in the channel the ticket came from, where
    that may be done now; else by mail, to the address the ticket came in with or
    Party's. Outside mail only the number and the sort of ticket are said."""
    ticket = tickets_by_id(db, scope=TenantScope(tenant_id), ids=[ticket_id])[ticket_id]
    road = link_road(db, tenant_id, ticket)
    channel, address, connection = road or ("email", "", None)
    if road is None:
        address = ticket.requester_email or ""
    party_id = (
        _account_party(db, tenant_id, ticket.customer_id)
        if not address and ticket.customer_id is not None
        else None
    )
    if party_id is not None:
        # one only claimed for them is none: the private link doesn't go there
        held = held_address(db, tenant_id, party_id, "email")
        address = "" if held is None else str(held[0])
    if not address:
        raise NoAddress()
    said = f"{ticket.number} {_sort(db, ticket)}"
    base = app_address(db, tenant_id)
    if not base:
        raise ConflictError(ADDRESS_NOT_SET.default, code="blocked")
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=f"ticket-answer:{ticket_id}:{expires_at.isoformat()}",
        on_conflict="return_existing",
        channel=channel,
        connection_id=connection,
        category="ticket",
        address=address,
        template_provenance="support_flows:ticket-answer",
        subject=ticket.title if channel == "email" else said,
        text=(f"{ticket.number} {ticket.title}" if channel == "email" else said)
        + f"\n\n{base}{_PATH}#{{secret}}",
        secret=token,
        secret_until=expires_at,
    )


def _page(request: Request, status: int = 200, **values: Any) -> HTMLResponse:
    import dotmac_forms

    forms = Path(dotmac_forms.__file__).resolve().parent / "templates"
    environment = jinja2.Environment(
        loader=jinja2.ChoiceLoader(
            [
                jinja2.FileSystemLoader(_HERE / "templates"),
                jinja2.PrefixLoader({"forms": jinja2.FileSystemLoader(forms)}),
                jinja2.FileSystemLoader(template_dir()),
            ]
        ),
        autoescape=True,
    )
    text = environment.get_template("support_flows/answer.html").render(
        csrf_token=getattr(request.state, "csrf_token", ""), base=_PATH, **values
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


def _limited(request: Request, code: str) -> Response | None:
    digest = confirmation._digest(code)
    try:
        over = public_page_over_limit(
            request,
            "ticket_answer",
            (("address:{address}", *_PER_ADDRESS), (f"code:{digest}", *_PER_CODE)),
        )
    except AccountAttemptUnavailable:  # tries can't be counted: nothing is answered
        return _page(request, 503, state="told", title="Try again later.")
    if over:
        return _page(request, 429, state="told", title="Try again later.")
    return None


def _asking(request: Request, title: str, code: str, problem: str = "") -> Response:
    return _page(
        request,
        422 if problem else 200,
        state="asking",
        title=title,
        code=code,
        problem=problem,
        sections=(Section("answer", title, _QUESTIONS),),
        values={},
    )


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix=_PATH, include_in_schema=False, dependencies=[Depends(require_csrf)]
)


@router.get("", response_model=None)
def landing(request: Request) -> Response:
    return _page(request, state="open", title="Your ticket")


@router.get("/page.js", response_model=None)
def script() -> Response:
    return Response(_SCRIPT, media_type="text/javascript", headers=_HEADERS)


def _opened(db: Session, tenant_id: UUID, code: str) -> tuple[Any, str] | None:
    """The waiting round and the ticket's title, or nothing."""
    scope = TenantScope(tenant_id)
    try:
        view = confirmation.open_link(db, scope=scope, token=code)
    except DomainError:
        return None
    ticket = tickets_by_id(db, scope=scope, ids=[view.ticket_id]).get(view.ticket_id)
    if view.state != "asked" or ticket is None:
        return None
    # whoever holds the link may not be whoever the words are meant for
    return view, f"{ticket.number} {_sort(db, ticket)}"


@router.post("/open", response_model=None)
def opened(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    found = _opened(db, tenant.id, code)
    if found is None:
        return _page(request, 404, state="told", title=_GONE)
    return _asking(request, found[1], code)


@router.post("/send", response_model=None)
def send(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    found = _opened(db, tenant.id, code)
    if found is None:
        return _page(request, 404, state="told", title=_GONE)
    view, title = found
    outcome = str(form.get("outcome", ""))
    if outcome not in ("yes", "no"):
        return _asking(request, title, code, "Choose yes or no.")
    answer = {
        "scope": TenantScope(tenant.id),
        "actor": TicketActor("system", ref="confirmation-link"),
        "holds": lambda _right: False,
        "ticket_id": view.ticket_id,
        "expected_version": 0,  # a link carries no version
        "via": "link",
        "proof": code,
    }
    try:
        if outcome == "yes":
            confirmation.confirm(db, **answer)
        else:
            confirmation.dispute(
                db, note=str(form.get("note", "")).strip()[:2000] or None, **answer
            )
    except DomainError:
        return _page(request, 404, state="told", title=_GONE)
    return _page(request, state="told", title="Thank you.")


__all__ = ["router", "send_link"]


def _rating_road(
    db: Session, tenant_id: UUID, subject_id: str
) -> tuple[str, str, UUID | None] | None:
    """A ticket's rating link goes where its other private links go."""
    ticket = tickets_by_id(
        db, scope=TenantScope(tenant_id), ids=[UUID(subject_id)]
    ).get(UUID(subject_id))
    return None if ticket is None else link_road(db, tenant_id, ticket)


def _rated_elsewhere(db: Session, tenant_id: UUID, subject_id: str) -> bool:
    from dotmac_support_flows.ticket_flow import rated_in_conversation

    return rated_in_conversation(db, TenantScope(tenant_id), UUID(subject_id))


rating_road.bind("ticket", rating_road.Rated(road=_rating_road, done=_rated_elsewhere))
