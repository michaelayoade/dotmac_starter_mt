"""The administrator's health page: every declared line, and the marks a person
makes on them. It names no module and no section."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNDECLARED,
    UNKNOWN,
    WORKING,
    context_for,
    health_sections,
    read_sections,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import (
    authorize_party,
    get_db,
    get_platform_db,
    require_tenant,
)
from dotmac_kernel.history_rights import HistoryReader, may_read
from dotmac_kernel.lists import STAFF
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import LocalizedText, qualified_route_name
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.routing import NoMatchFound

from dotmac_staff_workspace.list_words import WordBook
from dotmac_staff_workspace.web import not_available

HEALTH = "staff_workspace.health"
AUDIT_MARK = "staff_workspace.health.mark"
_PREFIX = "staff_workspace.health."

#: short key -> default, renameable like every other word.
WORDS = {
    "title": "Health",
    "since": "Since",
    "open": "Open",
    "state": "State",
    "shown_to": "Shown to",
    "operator": "Platform operator",
    UNDECLARED: "Tenancy not declared",
    WORKING: "Working",
    NOT_WORKING: "Not working",
    UNKNOWN: "Not known",
}
_TONES = {WORKING: "positive", NOT_WORKING: "negative", UNKNOWN: "warning"}

router = APIRouter(tags=["web"])


def declared_health_words() -> tuple[LocalizedText, ...]:
    return tuple(LocalizedText(_PREFIX + key, value) for key, value in WORDS.items())


def _book(request: Request, db: Session, tenant: Tenant) -> WordBook:
    from dotmac_kernel.wording import load_words

    registry = getattr(request.app.state, "wording_registry", None)
    return WordBook(registry, db, tenant.id, load_words)


def _page_url(request: Request, owner: str, page: str) -> str:
    """The section's list on this facet, or "" where it is not served."""
    here = getattr(request.state, "surface_context", None)
    if not page or here is None or not here.facet:
        return ""
    surface, route = page.split(":")
    try:
        return str(
            request.url_for(qualified_route_name(here.facet, owner, surface, route))
        )
    except NoMatchFound:
        return ""


@router.get("/app-health", name="app_health", response_model=None)
def app_health(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(HEALTH)),
) -> Response:
    book = _book(request, db, tenant)

    def word(key: str) -> str:
        return book.text(LocalizedText(_PREFIX + key, WORDS[key]), "staff_workspace")

    def may(code: str) -> bool:
        try:
            return authorize_party(db, tenant=tenant, party=party, code=code)
        except UndeclaredPermissionError:
            return False

    reader = HistoryReader(
        db,
        tenant.id,
        Viewer(party.id, may, STAFF, db=db),
        sees_gone=may("audit_history.read_gone"),
    )

    def said(line: Any) -> str:
        if line.of_record is None or may_read(reader, line.of_record, line.value):
            return str(line.value)
        return "•••"

    sections: list[dict[str, Any]] = []
    for item in read_sections(request.app, tenant.id):
        action = item.section.action
        sections.append(
            {
                "page": _page_url(request, item.owner, item.section.page),
                "code": item.section.code,
                "title": book.text(item.section.title, item.owner),
                "action": book.text(action.label, item.owner) if action else "",
                "elsewhere": [{"label": word("shown_to"), "text": word(item.elsewhere)}]
                if item.elsewhere
                else [],
                "lines": [
                    {
                        "ref": line.ref,
                        "facts": [
                            {"label": line.name, "text": said(line)},
                            {
                                "label": word("state"),
                                "badge": {
                                    "label": word(line.state),
                                    "tone": _TONES[line.state],
                                },
                            },
                            *(
                                [
                                    {
                                        "label": word("since"),
                                        "text": line.since.strftime(
                                            "%Y-%m-%d %H:%M UTC"
                                        ),
                                    }
                                ]
                                if line.since
                                else []
                            ),
                        ],
                    }
                    for line in item.lines
                ],
            }
        )
    return render(
        request,
        "staff_workspace/app_health.html",
        {
            "title": word("title"),
            "open": word("open"),
            "sections": sections,
            "mark_url": str(request.url_for(request.scope["route"].name + "_mark")),
            "csrf_token": getattr(request.state, "csrf_token", ""),
        },
    )


@router.post("/app-health", name="app_health_mark", response_model=None)
def app_health_mark(
    request: Request,
    section: str = Form(..., max_length=120),
    ref: str = Form(..., max_length=200),
    db: Session = Depends(get_db),
    platform_db: Session = Depends(get_platform_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(HEALTH)),
) -> Response:
    found = next(
        (s for _, s in health_sections(request.app) if s.code == section), None
    )
    if found is None or found.action is None:
        return not_available()
    context = context_for(request.app, found, tenant.id, db, platform_db)
    if context is None:
        return not_available()
    try:
        subject = found.action.run(context, ref, str(party.id))
    except LookupError:
        return not_available()
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=party.id,
        actor_type="user",
        actor_id=str(party.id),
        action=AUDIT_MARK,
        entity_type="health_line",
        entity_id=ref,
        details={"section": found.code, "subject": subject},
    )
    return RedirectResponse(request.url.path, status_code=303)
