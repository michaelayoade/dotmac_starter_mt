"""A signed-in person's own devices and password."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel import account_notices, address_confirmation, second_factor, sessions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.models import Party, SecondStepDevice, Tenant, UserCredential
from dotmac_kernel.person_picture import person_picture_road
from dotmac_kernel.security import hash_password, verify_password
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import current_session_policy, surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_staff_workspace.access import outside_pages
from dotmac_staff_workspace.forms import read_form
from dotmac_staff_workspace.signin.limits import Verdict, count_attempt, passed
from dotmac_staff_workspace.signin.service import NEW_PASSWORD_LENGTHS, withdraw
from dotmac_staff_workspace.signin.web import set_up_second_step

router = APIRouter(prefix="/access", tags=["web"])
_TEMPLATE = "access_admin/admin/access_admin/account.html"


def _credential(db: Session, tenant_id: UUID, party_id: UUID) -> UserCredential | None:
    return db.scalars(
        select(UserCredential).where(
            UserCredential.tenant_id == tenant_id,
            UserCredential.party_id == party_id,
        )
    ).first()


def _shown_to_be_them(
    db: Session, tenant: Tenant, party: Party, form: FormData
) -> tuple[str, str]:
    """``(refusal, proving)``. A borrowed session adds no address.

    Who has a password gives it again; who has an authenticator, a code of it;
    who has neither gets a second code at the address they sign in with
    (``proving``), so the old and the new address must both answer. Being signed
    in just now proves nothing: an outside service may do it without asking."""
    credential = _credential(db, tenant.id, party.id)
    if credential is not None:
        password = str(form.get("password", ""))
        if len(password) <= 1024 and verify_password(
            password, credential.password_hash
        ):
            return "", ""
        return "The current password is wrong", ""
    if second_factor.enrolled(db, tenant_id=tenant.id, party_id=party.id):
        code = str(form.get("authenticator_code", ""))[:16].strip()
        checked = second_factor.check(
            db, tenant_id=tenant.id, party_id=party.id, code=code, recovery=False
        )
        return ("" if checked.ok else "That authenticator code was not accepted"), ""
    if not party.email:
        return "Ask whoever manages people to add it", ""
    return "", party.email


def _photo(
    request: Request, db: Session, tenant: Tenant, party: Party
) -> dict[str, str] | None:
    """The person's own photo, where the company uses them."""
    road = person_picture_road()
    if road is None or not road.offered(db, tenant.id):
        return None
    give = road.address(request, "my_staff_photo_give")
    if not give:
        return None
    version = road.versions(db, tenant.id, [party.id]).get(party.id)
    shown = road.address(request, "staff_photo", party_id=party.id)
    return {
        "give": give,
        "remove": road.address(request, "my_staff_photo_remove") if version else "",
        "address": f"{shown}?v={version}" if version else "",
        "back": request.url.path,
    }


def _page(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    *,
    error: str | None = None,
    notice: str | None = None,
    sent: str = "",
) -> HTMLResponse:
    token = request.cookies.get(current_session_policy(request).cookie_name)
    own = sessions.own_sessions(db, tenant_id=tenant.id, party_id=party.id)
    remembered = db.scalars(
        select(SecondStepDevice)
        .where(
            SecondStepDevice.tenant_id == tenant.id,
            SecondStepDevice.party_id == party.id,
            SecondStepDevice.ended_at.is_(None),
            SecondStepDevice.expires_at > datetime.now(UTC),
        )
        .order_by(SecondStepDevice.created_at.desc())
    ).all()
    response = render(
        request,
        _TEMPLATE,
        {
            "photo": _photo(request, db, tenant, party),
            "outside": outside_pages.of_account(request, db, tenant, party),
            "page_title": "My devices",
            "sessions": [(row, sessions.is_current(row, token)) for row in own],
            "remembered": remembered,
            "error": error,
            "notice": notice,
            "may_set_up": _may_set_up(db, tenant, party),
            "confirms": address_confirmation.available(),
            "sent": sent,
            "held": address_confirmation.held(db, tenant.id, party.id),
            "has_password": _credential(db, tenant.id, party.id) is not None,
            "has_second_step": second_factor.enrolled(
                db, tenant_id=tenant.id, party_id=party.id
            ),
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account", name="account")
def account(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> HTMLResponse:
    return _page(request, db, tenant, party)


@router.post("/account/sessions/{session_id}/end", name="account_end_session")
def end_session(
    request: Request,
    session_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> RedirectResponse:
    withdraw(db, tenant, party.id, session_id=session_id)
    return RedirectResponse(surface_path(request, "account"), status_code=303)


@router.post("/account/sessions/end", name="account_end_all")
def end_all(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> RedirectResponse:
    withdraw(db, tenant, party.id)
    second_factor.end_devices(db, tenant_id=tenant.id, party_id=party.id)
    # This one is ended too: the next request goes to the sign-in page.
    return RedirectResponse(surface_path(request, "account"), status_code=303)


@router.post("/account/devices/{device_id}/end", name="account_forget_device")
def forget_device(
    request: Request,
    device_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> RedirectResponse:
    db.execute(
        update(SecondStepDevice)
        .where(
            SecondStepDevice.tenant_id == tenant.id,
            SecondStepDevice.party_id == party.id,
            SecondStepDevice.id == device_id,
        )
        .values(ended_at=datetime.now(UTC))
    )
    return RedirectResponse(surface_path(request, "account"), status_code=303)


def _may_set_up(db: Session, tenant: Tenant, party: Party) -> bool:
    """A second step somebody chooses: not set up, not required of them (that
    one needs an enrolment code), and a password to show first."""
    who = {"tenant_id": tenant.id, "party_id": party.id}
    return (
        _credential(db, tenant.id, party.id) is not None
        and not second_factor.enrolled(db, **who)
        and not second_factor.required(db, **who)
    )


@router.post("/account/second-step", response_model=None, name="account_second_step")
def set_up_step(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> Response:
    if not _may_set_up(db, tenant, party):
        return _page(request, db, tenant, party, error="This is not open to you")
    # Guesses at the password are limited like sign-in attempts.
    attempt = count_attempt(request, db, tenant, party.email or str(party.id))
    if attempt.verdict != Verdict.GO_ON:
        error = "Too many attempts. Try again later."
        return _page(request, db, tenant, party, error=error)
    credential = _credential(db, tenant.id, party.id)
    assert credential is not None
    password = str(form.get("password", ""))
    if len(password) > 1024 or not verify_password(password, credential.password_hash):
        return _page(request, db, tenant, party, error="The current password is wrong")
    passed(request, attempt)
    return set_up_second_step(request, db, tenant, party.id)


@router.post("/account/password", response_model=None, name="account_password")
def change_password(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse:
    current = str(form.get("current", ""))
    new = str(form.get("password", ""))
    low, high = NEW_PASSWORD_LENGTHS
    if new != str(form.get("confirm", "")):
        return _page(request, db, tenant, party, error="The passwords differ")
    if not low <= len(new) <= high:
        error = f"A password needs {low} to {high} characters"
        return _page(request, db, tenant, party, error=error)
    # Guesses at the current password are limited like sign-in attempts.
    attempt = count_attempt(request, db, tenant, party.email or str(party.id))
    if attempt.verdict != Verdict.GO_ON:
        error = "Too many attempts. Try again later."
        return _page(request, db, tenant, party, error=error)
    credential = db.scalars(
        select(UserCredential)
        .where(
            UserCredential.tenant_id == tenant.id,
            UserCredential.party_id == party.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if (
        credential is None
        or len(current) > 1024
        or not verify_password(current, credential.password_hash)
    ):
        error = "The current password is wrong"
        return _page(request, db, tenant, party, error=error)
    passed(request, attempt)
    credential.password_hash = hash_password(new)
    db.flush()
    token = request.cookies.get(current_session_policy(request).cookie_name)
    for row in sessions.own_sessions(db, tenant_id=tenant.id, party_id=party.id):
        if not sessions.is_current(row, token):
            sessions.end_sessions(
                db,
                tenant_id=tenant.id,
                party_id=party.id,
                reason="password_set",
                session_id=row.id,
            )
    second_factor.end_devices(db, tenant_id=tenant.id, party_id=party.id)
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_type="user",
        actor_id=str(party.id),
        actor_party_id=party.id,
        action="access_admin.password.change",
        entity_type="credential",
        entity_id=str(credential.id),
    )
    # the current password was asked, so it is never a first one
    account_notices.tell(db, tenant.id, party.id, "password")
    return _page(request, db, tenant, party, notice="Password changed.")


@router.post("/account/address", response_model=None, name="account_address_send")
def send_address_code(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse:
    # counted like sign-in attempts
    if (
        count_attempt(request, db, tenant, party.email or str(party.id)).verdict
        != Verdict.GO_ON
    ):
        error = "Too many attempts. Try again later."
        return _page(request, db, tenant, party, error=error)
    refusal, proving = _shown_to_be_them(db, tenant, party, form)
    if refusal:
        return _page(request, db, tenant, party, error=refusal)
    try:
        sent = address_confirmation.send(
            db,
            request,
            tenant_id=tenant.id,
            party_id=party.id,
            channel=str(form.get("channel", "")),
            address=str(form.get("address", ""))[:320],
            proving=proving,
        )
    except address_confirmation.AddressRefused as refused:
        return _page(request, db, tenant, party, error=str(refused))
    return _page(request, db, tenant, party, sent=sent)


@router.post("/account/address/stop", response_model=None, name="account_address_stop")
def stop_address(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse:
    if (
        count_attempt(request, db, tenant, party.email or str(party.id)).verdict
        != Verdict.GO_ON
    ):
        error = "Too many attempts. Try again later."
        return _page(request, db, tenant, party, error=error)
    refusal, proving = _shown_to_be_them(db, tenant, party, form)
    if refusal or proving:
        error = refusal or "Ask whoever manages people to remove it"
        return _page(request, db, tenant, party, error=error)
    which = str(form.get("which", ""))[:40]
    if not address_confirmation.stop(db, tenant.id, party.id, which):
        return _page(request, db, tenant, party, error="That one stays")
    return _page(request, db, tenant, party, notice="No longer used.")


@router.post("/account/address/code", response_model=None, name="account_address_code")
def take_address_code(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(read_form),
) -> HTMLResponse:
    sent = str(form.get("sent", ""))[:40]
    if not address_confirmation.take(
        db,
        tenant_id=tenant.id,
        party_id=party.id,
        sent=sent,
        code=str(form.get("code", ""))[:16],
        proof=str(form.get("proof", ""))[:16],
    ):
        error = "That code was not accepted"
        return _page(request, db, tenant, party, error=error, sent=sent)
    return _page(request, db, tenant, party, notice="Address confirmed.")
