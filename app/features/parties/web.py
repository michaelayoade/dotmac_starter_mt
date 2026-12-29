"""Parties' web (HTMX) surface: `/admin/parties` list/create/detail/delete/edit.

Mirrors `dotmac_staff_workspace.signin.web`/`app.features.web.web`'s established shape —
`require_web_auth` on every route, thin wrappers (no direct DB query in this
file; all of that lives in `app.features.parties.service`), `render()` for
every HTML response.

HTMX fragment-vs-full convention (ported from
`SUB:templates/admin/customers/index.html`+`_table.html`, per the task
brief): `GET /admin/parties` returns `admin/parties/_table.html` (the table
only) when the request carries an `HX-Request` header — every search/filter/
pagination interaction on the index page is an `hx-get` back to this same
route, threading `q`/`party_type`/`page` through query params — and the full
`admin/parties/index.html` page (shell + filters + the same table, included
once) otherwise.

Create success and delete both redirect the same way `dotmac_staff_workspace.signin.web.
login_submit` does: a real 302 PLUS an additive `HX-Redirect` header, so a
plain (non-htmx) client just follows the 302 and an htmx client (the
`hx-post` forms/buttons these templates use) does a full browser navigation
instead of trying to swap a redirect's followed body into the triggering
element. A validation failure on create re-renders `create.html` at 200 with
field errors — same "re-render, don't redirect" convention as
`dotmac_staff_workspace.signin.web.login_submit`'s bad-credentials path.

`GET`/`POST /admin/parties/{id}/edit` (Task 5) follow the identical
re-render-on-failure / HX-Redirect-on-success shape, but there is only ONE
form per party (type-appropriate — person or organization — determined by
the already-persisted `party.party_type`, never a user-supplied value), not
a tab-toggle between two: `party_type` is immutable, so the edit screen
never offers a choice. `parties_service.update_person_party`/
`update_organization_party` are the single write-owner of the recomputed
`display_name` projection (see docs/ARCHITECTURE.md's "Known dual-writer:
Parties" section) — this router only validates, authorizes (via
`require_web_auth`), and delegates.
"""

from __future__ import annotations

import math
from typing import Any
from uuid import UUID

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.record_versions import require_same, stamp
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_auth, require_web_permission
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.features.parties import service as parties_service
from app.features.parties.schemas import (
    OrganizationPartyCreate,
    OrganizationPartyUpdate,
    PersonPartyCreate,
    PersonPartyUpdate,
)

router = APIRouter(prefix="/admin/parties", tags=["web"])

PAGE_SIZE = 20
_VALID_TABS = {"person", "organization"}


def _party_type_filter(value: str | None) -> PartyType | None:
    """`?party_type=` query param -> `PartyType | None`.

    An unrecognized value (garbled query string, stale bookmark) degrades to
    "no filter" rather than a 422 — this is a search filter, not a payload
    schema; being permissive here matches `list_parties`'s own optional
    `party_type` shape.
    """
    if not value:
        return None
    try:
        return PartyType(value)
    except ValueError:
        return None


def _field_errors(exc: ValidationError) -> dict[str, str]:
    errors: dict[str, str] = {}
    for error in exc.errors():
        loc = error.get("loc", ())
        field = str(loc[0]) if loc else "_form"
        errors[field] = str(error.get("msg", "Invalid value"))
    return errors


def _render_create_form(
    request: Request,
    *,
    active_tab: str,
    errors: dict[str, dict[str, str]] | None = None,
    form: dict[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        request,
        "admin/parties/create.html",
        {
            "active_nav": "parties",
            "page_title": "New Party",
            "party_type": active_tab if active_tab in _VALID_TABS else "person",
            "errors": errors or {},
            "form": form or {},
        },
        status_code=status_code,
    )


def _shown(party: Party) -> dict[str, object]:
    """What the edit page draws: the save refuses when it is no longer so."""
    person, org = party.person_profile, party.organization_profile
    return {
        "email": party.email,
        "first_name": person.first_name if person else None,
        "last_name": person.last_name if person else None,
        "legal_name": org.legal_name if org else None,
    }


def _require_shown(db: Session, party: Party, given: str) -> None:
    db.refresh(party, with_for_update=True)
    require_same(stamp(_shown(party)), given)


def _render_edit_form(
    request: Request,
    *,
    party: Party,
    errors: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        request,
        "admin/parties/edit.html",
        {
            "active_nav": "parties",
            "page_title": f"Edit {party.display_name}",
            "party": party,
            "seen": stamp(_shown(party)),
            "errors": errors or {},
            "form": form or {},
        },
        status_code=status_code,
    )


def _needs(*codes: str) -> list[Any]:
    """The door is not a right: each page asks its own."""
    return [Depends(require_web_permission(*codes))]


#: These pages show everybody, not only who is behind a record one may see.
_SEE = "party.see_all"
_READ = _needs(_SEE)
_CHANGE = _needs("parties.party.change", _SEE)
_DELETE = _needs("parties.party.delete", _SEE)


@router.get("", dependencies=_READ)
def index(
    request: Request,
    q: str | None = None,
    party_type: str | None = None,
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
) -> HTMLResponse:
    parsed_type = _party_type_filter(party_type)
    offset = (page - 1) * PAGE_SIZE
    parties = parties_service.search_parties(
        db, q=q, party_type=parsed_type, limit=PAGE_SIZE, offset=offset
    )
    total = parties_service.count_parties(db, q=q, party_type=parsed_type)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    context = {
        "parties": parties,
        # each delete button carries what this list showed
        "seen_of": {party.id: stamp(_shown(party)) for party in parties},
        "q": q or "",
        "party_type": party_type or "",
        "page": page,
        "total": total,
        "total_pages": total_pages,
    }
    if request.headers.get("HX-Request"):
        return render(request, "admin/parties/_table.html", context)
    context.update({"active_nav": "parties", "page_title": "Parties"})
    return render(request, "admin/parties/index.html", context)


@router.get("/create", dependencies=_CHANGE)
def create_form(
    request: Request,
    party_type: str = "person",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
) -> HTMLResponse:
    return _render_create_form(request, active_tab=party_type)


async def _read_form(request: Request) -> FormData:
    """Read the form in a dependency so the handler itself can be a plain `def`
    (run in a worker thread) and never block the event loop on database work."""
    return await request.form()


@router.post("/people", response_model=None, dependencies=_CHANGE)
def create_person(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    form_data = request_form
    raw = {
        "first_name": str(form_data.get("first_name", "")).strip(),
        "last_name": str(form_data.get("last_name", "")).strip(),
        "email": str(form_data.get("email", "")).strip(),
    }
    try:
        payload = PersonPartyCreate(**raw)
    except ValidationError as exc:
        return _render_create_form(
            request,
            active_tab="person",
            errors={"person": _field_errors(exc)},
            form=raw,
        )

    try:
        party = parties_service.create_person_party(db, tenant, payload)
    except ConflictError as exc:
        return _render_create_form(
            request,
            active_tab="person",
            errors={"person": {"_form": str(exc)}},
            form=raw,
        )

    detail_url = f"/admin/parties/{party.id}"
    response = RedirectResponse(url=detail_url, status_code=302)
    response.headers["HX-Redirect"] = detail_url
    return response


@router.post("/organizations", response_model=None, dependencies=_CHANGE)
def create_organization(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    form_data = request_form
    raw = {
        "legal_name": str(form_data.get("legal_name", "")).strip(),
        "email": str(form_data.get("email", "")).strip(),
    }
    try:
        payload = OrganizationPartyCreate(
            legal_name=raw["legal_name"], email=raw["email"] or None
        )
    except ValidationError as exc:
        return _render_create_form(
            request,
            active_tab="organization",
            errors={"organization": _field_errors(exc)},
            form=raw,
        )

    try:
        party = parties_service.create_organization_party(db, tenant, payload)
    except ConflictError as exc:
        return _render_create_form(
            request,
            active_tab="organization",
            errors={"organization": {"_form": str(exc)}},
            form=raw,
        )

    detail_url = f"/admin/parties/{party.id}"
    response = RedirectResponse(url=detail_url, status_code=302)
    response.headers["HX-Redirect"] = detail_url
    return response


@router.get("/{party_id}", dependencies=_READ)
def detail(
    request: Request,
    party_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
) -> HTMLResponse:
    party = parties_service.get_party(db, party_id)
    return render(
        request,
        "admin/parties/detail.html",
        {
            "active_nav": "parties",
            "page_title": party.display_name,
            "party": party,
            "seen": stamp(_shown(party)),
        },
    )


@router.get("/{party_id}/edit", dependencies=_CHANGE)
def edit_form(
    request: Request,
    party_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
) -> HTMLResponse:
    party = parties_service.get_party(db, party_id)
    return _render_edit_form(request, party=party)


@router.post("/{party_id}/edit", response_model=None, dependencies=_CHANGE)
def edit_submit(
    request: Request,
    party_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    party = parties_service.get_party(db, party_id)
    form_data = request_form
    try:
        _require_shown(db, party, str(form_data.get("seen", "")))
    except ConflictError as exc:
        typed = {
            name: str(value)
            for name, value in form_data.items()
            if name != "own_code"  # a code is never drawn back
        }
        return _render_edit_form(
            request, party=party, errors={"_form": str(exc)}, form=typed
        )

    if party.party_type == PartyType.person:
        raw = {
            "first_name": str(form_data.get("first_name", "")).strip(),
            "last_name": str(form_data.get("last_name", "")).strip(),
            "email": str(form_data.get("email", "")).strip(),
        }
        try:
            person_payload = PersonPartyUpdate(
                first_name=raw["first_name"],
                last_name=raw["last_name"],
                email=raw["email"] or None,
            )
        except ValidationError as exc:
            return _render_edit_form(
                request, party=party, errors=_field_errors(exc), form=raw
            )
        try:
            parties_service.update_person_party(
                db,
                party_id,
                person_payload,
                actor_party_id=auth["party"].id,
                own_code=str(form_data.get("own_code", "")),
            )
        except ConflictError as exc:
            return _render_edit_form(
                request, party=party, errors={"_form": str(exc)}, form=raw
            )
    else:
        raw = {
            "legal_name": str(form_data.get("legal_name", "")).strip(),
            "email": str(form_data.get("email", "")).strip(),
        }
        try:
            organization_payload = OrganizationPartyUpdate(
                legal_name=raw["legal_name"], email=raw["email"] or None
            )
        except ValidationError as exc:
            return _render_edit_form(
                request, party=party, errors=_field_errors(exc), form=raw
            )
        try:
            parties_service.update_organization_party(
                db,
                party_id,
                organization_payload,
                actor_party_id=auth["party"].id,
                own_code=str(form_data.get("own_code", "")),
            )
        except ConflictError as exc:
            return _render_edit_form(
                request, party=party, errors={"_form": str(exc)}, form=raw
            )

    detail_url = f"/admin/parties/{party_id}"
    response = RedirectResponse(url=detail_url, status_code=302)
    response.headers["HX-Redirect"] = detail_url
    return response


@router.post("/{party_id}/delete", response_model=None, dependencies=_DELETE)
def delete(
    request: Request,
    party_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    auth: dict = Depends(require_web_auth),
) -> RedirectResponse:
    # the button carries what its page showed
    _require_shown(
        db,
        parties_service.get_party(db, party_id),
        request.query_params.get("seen", ""),
    )
    parties_service.delete_party(db, party_id, actor_party_id=auth["party"].id)
    response = RedirectResponse(url="/admin/parties", status_code=302)
    response.headers["HX-Redirect"] = "/admin/parties"
    return response


__all__ = ["router"]
