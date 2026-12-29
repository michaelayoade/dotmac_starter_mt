"""Signing in through another provider: a person links and unlinks their own
account; whoever manages users switches a connection on and may remove somebody's
link; only a super administrator, signed in with a password, puts a connection
off. Every one of these asks the presser's own authenticator code."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel import account_notices, external_sign_in, sessions, staff_sign_in
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.external_identity import bind_external_identity
from dotmac_kernel.identity_admin import lock_parties
from dotmac_kernel.models import (
    AuthSession,
    ExternalIdentityBinding,
    Party,
    PartyRoleGrant,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.permissions import STAFF_ROLE
from dotmac_kernel.role_rights import has_super_role
from dotmac_kernel.security import verify_password
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party, require_web_permission
from dotmac_kernel.web_surfaces import current_session_policy, surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_staff_workspace.access import own_code
from dotmac_staff_workspace.access.people import may_act_on
from dotmac_staff_workspace.forms import read_form
from dotmac_staff_workspace.signin.limits import Verdict, count_attempt, passed

router = APIRouter(prefix="/access", tags=["web"])
_PAGE = "access_admin/admin/access_admin/outside.html"
_TOLD = "access_admin/admin/access_admin/outside_told.html"
_managing = require_web_permission(staff_sign_in.RIGHT)


def _own_session(
    request: Request, db: Session, tenant: Tenant, party: Party
) -> AuthSession | None:
    token = request.cookies.get(current_session_policy(request).cookie_name)
    found = sessions.find(db, tenant_id=tenant.id, token=token) if token else None
    return found if found is not None and found.party_id == party.id else None


def names(db: Session, tenant_id: UUID) -> dict[str, str]:
    return {code: name for code, name, _ in external_sign_in.connections(db, tenant_id)}


def _audit(
    db: Session,
    tenant: Tenant,
    actor: Party,
    action: str,
    party_id: UUID,
    **details: object,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action=action,
        entity_type="party",
        entity_id=str(party_id),
        details=dict(details),
    )
    db.flush()


def of_account(
    request: Request, db: Session, tenant: Tenant, party: Party
) -> dict[str, object]:
    """What the person's own page shows about other providers."""
    named = names(db, tenant.id)
    held = staff_sign_in.links(db, tenant.id, party_id=party.id)
    linked = {link.provider_binding for link in held}
    on = staff_sign_in.on_codes(db, tenant.id)
    session = _own_session(request, db, tenant, party)
    waiting = session and external_sign_in.waiting_link(
        db, tenant.id, party_id=party.id, session_id=session.id
    )
    return {
        "links": [
            (link.id, named.get(link.provider_binding, "A connection that is off"))
            for link in held
        ],
        "offered": sorted(
            (code, name)
            for code, name in named.items()
            if code in on and code not in linked
        ),
        "waiting": (named.get(waiting.connection_code, ""), waiting.shown)
        if waiting
        else None,
    }


def _told(request: Request, message: str) -> HTMLResponse:
    return render(request, _TOLD, {"page_title": "Outside sign-in", "message": message})


def _back(request: Request, local: str, **params: object) -> RedirectResponse:
    return RedirectResponse(url=surface_path(request, local, **params), status_code=303)


@router.post("/account/outside/confirm", name="outside_confirm", response_model=None)
def confirm(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    session = _own_session(request, db, tenant, party)
    waiting = session and external_sign_in.waiting_link(
        db, tenant.id, party_id=party.id, session_id=session.id
    )
    if not waiting:
        return _told(request, "There is nothing to confirm. Start again.")
    # the code alone: no password, recovery code or remembered device does it
    if refused := own_code.refusal(tenant.id, party.id, str(form.get("code", ""))):
        return _told(request, refused)
    code = waiting.connection_code
    lock_parties(db, tenant_id=tenant.id, party_ids=(party.id,))
    row = staff_sign_in.connection(db, tenant.id, code)
    if row is None or not row.is_on:
        return _told(request, "That connection is switched off.")
    # one account at one provider is one person, however often it is registered
    if db.scalar(
        select(ExternalIdentityBinding.id)
        .where(
            ExternalIdentityBinding.tenant_id == tenant.id,
            ExternalIdentityBinding.issuer == waiting.issuer,
            ExternalIdentityBinding.subject == waiting.subject,
            ExternalIdentityBinding.party_id != party.id,
        )
        .limit(1)
    ):
        return _told(request, "That account is linked to another record.")
    try:
        link = bind_external_identity(
            db,
            tenant=tenant,
            party=party,
            provider_binding=code,
            issuer=str(waiting.issuer),
            subject=str(waiting.subject),
            bound_by=str(party.id),
            reason="linked by the person",
        )
    except ConflictError:
        return _told(
            request,
            "That account can't be linked: it is linked already, perhaps to an "
            "earlier record of yours. Ask whoever manages users.",
        )
    db.delete(waiting)
    _audit(
        db,
        tenant,
        party,
        "access_admin.sign_in.linked",
        party.id,
        connection=code,
        link=str(link.id),
    )
    account_notices.tell(db, tenant.id, party.id, "linked")
    return _back(request, "account")


@router.post(
    "/account/outside/{link_id}/unlink", name="outside_unlink", response_model=None
)
def unlink_own(
    request: Request,
    link_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    held = staff_sign_in.links(db, tenant.id, party_id=party.id)
    link = next((item for item in held if item.id == link_id), None)
    if link is None:
        return _back(request, "account")
    has_password = db.scalar(
        select(UserCredential.id).where(
            UserCredential.tenant_id == tenant.id,
            UserCredential.party_id == party.id,
        )
    )
    if not has_password:
        return _told(request, "Set a password first: this is your only way in.")
    if refused := own_code.refusal(tenant.id, party.id, str(form.get("code", ""))):
        return _told(request, refused)
    _audit(
        db,
        tenant,
        party,
        "access_admin.sign_in.unlinked",
        party.id,
        connection=link.provider_binding,
        link=str(link.id),
    )
    staff_sign_in.unlink(db, tenant, link)
    return _back(request, "account")


@router.post(
    "/{party_id}/outside/{link_id}/unlink",
    name="outside_unlink_theirs",
    response_model=None,
)
def unlink_theirs(
    request: Request,
    party_id: UUID,
    link_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    actor: Party = Depends(_managing),
    form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    try:
        may_act_on(db, tenant, actor, party_id)
    except ConflictError as refused:
        return _told(request, str(refused))
    held = staff_sign_in.links(db, tenant.id, party_id=party_id)
    link = next((item for item in held if item.id == link_id), None)
    if link is None:
        return _back(request, "detail", party_id=party_id)
    if refused_code := own_code.refusal(tenant.id, actor.id, str(form.get("code", ""))):
        return _told(request, refused_code)
    _audit(
        db,
        tenant,
        actor,
        "access_admin.sign_in.unlinked",
        party_id,
        connection=link.provider_binding,
        link=str(link.id),
    )
    staff_sign_in.unlink(db, tenant, link)
    return _back(request, "detail", party_id=party_id)


def _staff(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    rows = db.execute(
        select(Party.id, Party.display_name, Party.email)
        .join(
            PartyRoleGrant,
            (PartyRoleGrant.tenant_id == Party.tenant_id)
            & (PartyRoleGrant.party_id == Party.id),
        )
        .join(
            Role,
            (Role.tenant_id == PartyRoleGrant.tenant_id)
            & (Role.id == PartyRoleGrant.role_id),
        )
        .where(
            Party.tenant_id == tenant_id,
            Party.is_active.is_(True),
            Role.slug == STAFF_ROLE,
        )
    )
    return [
        (party_id, name if email else f"{name} (no e-mail address)")
        for party_id, name, email in rows
    ]


@router.get("/outside-sign-in", name="outside_sign_in")
def page(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(_managing),
) -> HTMLResponse:
    found = {
        code: name for code, name, _ in external_sign_in.connections(db, tenant.id)
    }
    on = staff_sign_in.on_codes(db, tenant.id)
    staff = _staff(db, tenant.id)
    listed = [
        {
            "code": code,
            "name": found.get(code, "A connection that is off"),
            "on": code in on,
            "ready": staff_sign_in.readiness(db, tenant.id, code, staff)
            if code in on
            else None,
        }
        for code in sorted(set(found) | on)
    ]
    session = _own_session(request, db, tenant, party)
    return render(
        request,
        _PAGE,
        {
            "active_nav": "access",
            "page_title": "Outside sign-in",
            "connections": listed,
            "may_switch": has_super_role(db, tenant.id, party.id),
            "may_stop": has_super_role(db, tenant.id, party.id)
            and session is not None
            and session.began == staff_sign_in.PASSWORD,
        },
    )


@router.post("/outside-sign-in/on", name="outside_on", response_model=None)
def switch_on(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(_managing),
    form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    # it opens a new way in for the whole staff (D-881)
    if not has_super_role(db, tenant.id, party.id):
        return _told(request, "Only a super administrator switches this on.")
    code = str(form.get("connection", ""))
    found = {
        item: issuer for item, _, issuer in external_sign_in.connections(db, tenant.id)
    }
    if code not in found:
        return _told(request, "That connection is not on.")
    if refused := own_code.refusal(tenant.id, party.id, str(form.get("code", ""))):
        return _told(request, refused)
    on = staff_sign_in.on_codes(db, tenant.id) - {code}
    if any(found.get(other) == found[code] for other in on):
        return _told(
            request,
            "Another connection that staff use names the same provider address.",
        )
    claim = str(form.get("claim_name", "")).strip()[:64]
    value = str(form.get("claim_value", "")).strip()[:200]
    if bool(claim) != bool(value):
        return _told(request, "Say both the claim and its value, or neither.")
    row = staff_sign_in.to_switch_on(db, tenant.id, code)
    row.is_on, row.changed_by = True, party.id
    row.claim_name, row.claim_value = claim, value
    db.flush()
    _audit(
        db,
        tenant,
        party,
        "access_admin.sign_in.connection_on",
        party.id,
        connection=code,
        only=claim,
    )
    return _back(request, "outside_sign_in")


@router.post("/outside-sign-in/off", name="outside_off", response_model=None)
def switch_off(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(_managing),
    form: FormData = Depends(read_form),
) -> HTMLResponse | RedirectResponse:
    """So at this moment one super administrator has just shown that they get in
    without any provider. Asks the provider nothing."""
    session = _own_session(request, db, tenant, party)
    if not has_super_role(db, tenant.id, party.id):
        return _told(request, "Only a super administrator does this.")
    if session is None or session.began != staff_sign_in.PASSWORD:
        return _told(request, "Sign out, sign in with your password, and try again.")
    reason = str(form.get("reason", "")).strip()[:500]
    if not reason:
        return _told(request, "Say why.")
    attempt = count_attempt(request, db, tenant, party.email or str(party.id))
    if attempt.verdict != Verdict.GO_ON:
        return _told(request, "Too many attempts. Try again later.")
    held = db.scalar(
        select(UserCredential.password_hash).where(
            UserCredential.tenant_id == tenant.id,
            UserCredential.party_id == party.id,
        )
    )
    password = str(form.get("password", ""))
    if not held or len(password) > 1024 or not verify_password(password, held):
        return _told(request, "The current password is wrong.")
    passed(request, attempt)
    if refused := own_code.refusal(tenant.id, party.id, str(form.get("code", ""))):
        return _told(request, refused)
    code = str(form.get("connection", ""))
    if code not in staff_sign_in.on_codes(db, tenant.id):
        return _back(request, "outside_sign_in")
    removed = staff_sign_in.stop(db, tenant, code, by=party.id)
    _audit(
        db,
        tenant,
        party,
        "access_admin.sign_in.connection_off",
        party.id,
        connection=code,
        reason=reason,
        links=removed,
    )
    return _back(request, "outside_sign_in")


__all__ = ["names", "of_account", "router"]
