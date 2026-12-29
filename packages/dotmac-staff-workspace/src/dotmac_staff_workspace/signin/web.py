"""Staff sign-in's facet-relative browser routes: login page, login submit, logout.

Mounted by the assembly under its staff facet (for example `/admin`), so no route
here names a prefix; the facet's login, landing and logout paths come from the
request's surface context, and the cookie mechanics from the assembly-owned
session policy. If a request carries no composed surface or session policy the
route refuses (500 via `WebSurfaceError`) rather than guessing a path or cookie.

`GET`/`POST` login are pre-authentication by definition and are the facet's
`entry_routes`. The second sign-in step and choosing a password by one-time link
use the same two routes, so they need no other way in before authentication.
`POST logout` carries `require_tenant` only: ending your own
session needs no role, and CSRF (not a role check) is what stops a forced
logout. A missing, expired, garbled or foreign-tenant cookie still redirects to
the login page.

Every response from these routes is `Cache-Control: no-store`.

No database queries here: the decision lives in `dotmac_staff_workspace.signin.service`.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import quote, unquote
from uuid import UUID

from dotmac_kernel import external_sign_in, known_browser, second_factor, sessions
from dotmac_kernel.branding import get_request_branding
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.rate_limit import trusted_client_address
from dotmac_kernel.models import AuthSession, Party, Tenant
from dotmac_kernel.open_pages import counts_sign_in
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import is_secure_request, require_web_party, safe_next_url
from dotmac_kernel.web_surfaces import (
    STAFF,
    BrowserSessionPolicy,
    SurfaceContext,
    WebSurfaceError,
    current_session_policy,
)
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_staff_workspace.forms import read_form
from dotmac_staff_workspace.signin import account_links, service
from dotmac_staff_workspace.signin.limits import Verdict, count_attempt, passed

router = APIRouter(tags=["web"])

_PKG_DIR = Path(__file__).resolve().parent
_LOGIN_TEMPLATE = "staff_auth/login.html"
_GENERIC_ERROR = "Invalid e-mail or password"
_REQUIRED_ERROR = "E-mail and password are required"
_TOO_MANY_ERROR = "Too many sign-in attempts. Try again later."
_UNAVAILABLE_ERROR = "Sign-in is unavailable. Try again shortly."
_NO_STORE = "no-store"
_STEP_TEMPLATE = "staff_auth/second_step.html"
_PASSWORD_TEMPLATE = "staff_auth/set_password.html"  # noqa: S105 - a file name
#: Cookies of the sign-in path only: the pending sign-in and a remembered device.
_PENDING_COOKIE = "second_step"
_DEVICE_COOKIE = "second_step_device"
_PENDING_SECONDS = 10 * 60
_STEP_ERRORS = {
    "refused": "That code was not accepted",
    "locked": _TOO_MANY_ERROR,
    "unavailable": "Your code cannot be checked. Ask for a reset.",
    "restart": "Sign in again",
}
_LINK_ERROR = "This link no longer works"
_LINK_REFUSED = (
    "That account could not be linked. Sign in, open My devices and try again."
)
_FORGOT_TEMPLATE = "staff_auth/forgot_password.html"
_LINK_SENT = "If that account exists, a link is on its way"


def template_dir() -> Path:
    return _PKG_DIR / "templates"


def static_dir() -> Path:
    return _PKG_DIR / "static"


def _context(request: Request) -> SurfaceContext:
    context = getattr(request.state, "surface_context", None)
    if (
        not isinstance(context, SurfaceContext)
        or not context.facet
        or not context.login_path
        or not context.landing_path
    ):
        raise WebSurfaceError("staff sign-in was mounted without a composed facet")
    return context


_URL_CHARS = re.compile(r"(?:[A-Za-z0-9\-._~!$&'()*+,;=:@/?]|%[0-9A-Fa-f]{2})*")
_MAX_NEXT = 2048


def _next_url(raw: str | None, context: SurfaceContext) -> str:
    """A same-facet path, exactly as given, or the landing path.

    Refused (landing instead): anything outside plain RFC 3986 characters
    (so no backslash, control character or non-ASCII), a percent escape that
    does not decode in at most three rounds, a decoded backslash, control
    character or leading `//`, any `.` or `..` path segment after decoding (so
    `%2e%2e` and `%252e%252e` too), and anything outside the facet prefix once
    decoded. An accepted value is returned untouched: it is never re-encoded
    here or by the redirect, so `%2F` is not turned into `%252F`.
    """
    default = context.landing_path or ""
    if not raw or len(raw) > _MAX_NEXT or not _URL_CHARS.fullmatch(raw):
        return default
    decoded = raw
    for _ in range(3):
        step = unquote(decoded)
        if step == decoded:
            break
        decoded = step
    else:
        return default
    if any(ch == "\\" or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded):
        return default
    path = decoded.split("?", 1)[0].split("#", 1)[0]
    if path.startswith("//") or any(seg in {".", ".."} for seg in path.split("/")):
        return default
    # Segments of the path as written, decoded one by one, BEFORE the decoded
    # string is split: `a%3F/../x` must not hide `..` behind a decoded `?`.
    for segment in raw.split("?", 1)[0].split("#", 1)[0].split("/"):
        piece = segment
        for _ in range(3):
            piece = unquote(piece)
        if piece in {".", ".."} or any(ch in piece for ch in "/?#\\"):
            return default
    prefix = context.url_prefix or None
    # The decoded PATH is judged (a decoded query may hold spaces or `://` text);
    # the raw value as a whole is judged by the kernel guard below.
    if safe_next_url(path, default=default, allowed_prefix=prefix) != path:
        return default
    if safe_next_url(raw, default=default, allowed_prefix=prefix) != raw:
        return default
    return raw


def _admission_permission(request: Request, context: SurfaceContext) -> str:
    """The facet's own admission permission. A facet without one is a
    configuration defect: refuse rather than sign anyone in unchecked."""
    registry = getattr(request.app.state, "web_surface_registry", None)
    code = registry.facet(context.facet).admission_permission if registry else None
    if not code:
        raise WebSurfaceError("the staff facet declares no admission permission")
    return code


def _evidence(request: Request) -> tuple[str | None, str | None]:
    """Client address as the kernel limiter resolves it (trusted proxies only),
    and the user agent as sent. Both are stored as data, never interpreted."""
    return trusted_client_address(request) or None, request.headers.get("user-agent")


def _note_providers(
    request: Request, db: Session, tenant: Tenant, context: SurfaceContext
) -> None:
    """Which outside providers the sign-in page offers, on every showing."""
    request.state.sign_in_providers = external_sign_in.providers_for(
        request,
        db,
        tenant.id,
        audience=STAFF,
        path=context.login_path or "/",
    )


def _page(
    request: Request, context: SurfaceContext, next_url: str, error: str | None
) -> HTMLResponse:
    response = render(
        request,
        _LOGIN_TEMPLATE,
        {
            "next_url": next_url,
            "error": error,
            "providers": getattr(request.state, "sign_in_providers", ()),
        },
    )
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _secure(request: Request) -> bool:
    return is_secure_request(request) or settings.is_production


def _set_path_cookie(
    response: Response,
    request: Request,
    context: SurfaceContext,
    name: str,
    value: str,
    seconds: int,
) -> None:
    response.set_cookie(
        key=name,
        value=value,
        httponly=True,
        secure=_secure(request),
        samesite="lax",
        path=context.login_path or "/",
        max_age=seconds,
    )


def _drop_path_cookie(response: Response, context: SurfaceContext, name: str) -> None:
    response.delete_cookie(name, path=context.login_path or "/")


def _session_cookie(
    response: Response,
    request: Request,
    session: BrowserSessionPolicy,
    token: str,
    seconds: int,
) -> None:
    response.set_cookie(
        key=session.cookie_name,
        value=token,
        httponly=session.http_only,
        secure=is_secure_request(request)
        or (settings.is_production and session.secure_in_production),
        samesite=session.same_site,
        path=session.cookie_path,
        max_age=seconds,
    )


def _remember_browser(
    response: Response,
    request: Request,
    db: Session,
    tenant: Tenant,
    account: str,
) -> None:
    stamp = service.browser_stamp(db, tenant, account)
    if stamp is not None:
        known_browser.remember(
            response,
            request,
            scope=str(tenant.id),
            account=account,
            stamp=stamp,
            secure=is_secure_request(request),
        )


def _step_page(
    request: Request,
    next_url: str,
    step: service.PendingStep | None,
    *,
    error: str | None = None,
    codes: tuple[str, ...] = (),
) -> HTMLResponse:
    secret = step.secret if step else None
    uri = None
    if step and secret:
        brand = getattr(getattr(request.state, "branding", None), "name", None)
        issuer = quote(brand or "Staff", safe="")
        uri = (
            f"otpauth://totp/{issuer}:{quote(step.account, safe='')}"
            f"?secret={secret}&issuer={issuer}"
        )
    response = render(
        request,
        _STEP_TEMPLATE,
        {
            "next_url": next_url,
            "step": step,
            "error": error,
            "codes": codes,
            "uri": uri,
            "secret": " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
            if secret
            else None,
        },
    )
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _password_page(
    request: Request, *, link: str = "", error: str | None = None
) -> HTMLResponse:
    response = render(request, _PASSWORD_TEMPLATE, {"link": link, "error": error})
    response.headers["Cache-Control"] = _NO_STORE
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/login", response_model=None, name="login_page")
def login_page(
    request: Request,
    next: str | None = None,
    choose: str | None = None,
    forgot: str | None = None,
    restart: str | None = None,
    provider: str | None = None,
    link: str | None = None,
    code: str | None = None,
    state: str | None = None,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    context = _context(request)
    _note_providers(request, db, tenant, context)
    # Pre-auth page: the tenant's saved branding shows before anyone signs in.
    get_request_branding(request, db)
    if choose:
        # The link's value is in the fragment, which never reaches a server log.
        return _password_page(request)
    if forgot:
        return _forgot_page(request)
    next_url = _next_url(next, context)
    path = context.login_path or "/"
    account_page = f"{context.url_prefix}/access/account"
    if provider:
        own: dict[str, UUID] = {}
        if link:
            session_row = _own_session(request, db, tenant)
            if session_row is None:
                return _page(request, context, account_page, None)
            own = {"party_id": session_row.party_id, "session_id": session_row.id}
        started = external_sign_in.start(
            request,
            db,
            tenant,
            audience=STAFF,
            code=provider,
            path=path,
            **own,
        )
        return started or _page(request, context, next_url, _UNAVAILABLE_ERROR)
    if code and state:
        response: Response
        if external_sign_in.linking(request, db, tenant.id) is not None:
            # a link: never a sign-in, and only in the session that began it
            session_row = _own_session(request, db, tenant)
            held = session_row is not None and external_sign_in.hold_for_confirmation(
                request,
                db,
                tenant,
                code=code,
                state=state,
                path=path,
                party_id=session_row.party_id,
                session_id=session_row.id,
            )
            response = (
                RedirectResponse(url=account_page, status_code=303)
                if held
                else _page(request, context, next_url, _LINK_REFUSED)
            )
        else:
            found = external_sign_in.finish(
                request,
                db,
                tenant,
                audience=STAFF,
                code=code,
                state=state,
                path=path,
            )
            answer = found and continue_after_provider(
                request, db, tenant, found.party.id, found.binding_id
            )
            response = answer or _page(request, context, next_url, _GENERIC_ERROR)
        response.delete_cookie(external_sign_in.STATE_COOKIE, path=path)
        return response
    pending = request.cookies.get(_PENDING_COOKIE)
    if pending and not restart:
        step = service.pending_step(db, tenant, pending)
        if step is not None:
            return _step_page(request, next_url, step)
    page = _page(request, context, next_url, None)
    if pending:
        _drop_path_cookie(page, context, _PENDING_COOKIE)
    return page


@router.post("/login", response_model=None, name="login_submit")
@counts_sign_in
def login_submit(
    request: Request,
    form: FormData = Depends(read_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> HTMLResponse | RedirectResponse:
    # A plain `def`: FastAPI runs it in a worker thread, so the blocking
    # database and hashing work below cannot stall the event loop. The form is
    # read by the async dependency above, which is all that needs `await`.
    context = _context(request)
    _note_providers(request, db, tenant, context)
    session = current_session_policy(request)
    admission = _admission_permission(request, context)
    get_request_branding(request, db)
    if "forgot" in form:
        return _submit_forgot(request, context, form, db, tenant)
    if "link" in form:
        return _submit_password(request, context, form, db, tenant)
    if "step" in form:
        return _submit_step(request, context, form, db, tenant, admission)
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    next_url = _next_url(str(form.get("next", "")) or None, context)

    if not username or not password:
        return _page(request, context, next_url, _REQUIRED_ERROR)

    address, agent = _evidence(request)
    attempt = count_attempt(request, db, tenant, username)
    account = attempt.account
    if attempt.verdict is Verdict.UNAVAILABLE:
        page = _page(request, context, next_url, _UNAVAILABLE_ERROR)
        page.status_code, page.headers["Retry-After"] = 503, "5"
        return page
    if attempt.verdict is Verdict.WAIT:
        page = _page(request, context, next_url, _TOO_MANY_ERROR)
        page.status_code, page.headers["Retry-After"] = 429, str(attempt.wait)
        return page
    if attempt.verdict is Verdict.REFUSE:
        # The ordinary refusal, with the work of one.
        service.refuse_unchecked(db, tenant, client_address=address, user_agent=agent)
        return _page(request, context, next_url, _GENERIC_ERROR)

    result = service.sign_in(
        db,
        tenant,
        username,
        password,
        admission_permission=admission,
        previous_token=request.cookies.get(session.cookie_name),
        client_address=address,
        user_agent=agent,
        device=request.cookies.get(_DEVICE_COOKIE),
    )
    del password
    if result is None:
        return _page(request, context, next_url, _GENERIC_ERROR)
    passed(request, attempt)
    if isinstance(result, service.SecondStep):
        pending = service.pending_sign_in(db, tenant, result)
        page = _step_page(request, next_url, service.pending_step(db, tenant, pending))
        _set_path_cookie(
            page, request, context, _PENDING_COOKIE, pending, _PENDING_SECONDS
        )
        return page

    # 303: the browser follows with GET whatever the method was.
    response = RedirectResponse(url=next_url, status_code=303)
    _session_cookie(response, request, session, result, sessions.seconds_left(result))
    _remember_browser(response, request, db, tenant, account)
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _submit_step(
    request: Request,
    context: SurfaceContext,
    form: FormData,
    db: Session,
    tenant: Tenant,
    admission: str,
) -> HTMLResponse | RedirectResponse:
    session = current_session_policy(request)
    address, agent = _evidence(request)
    next_url = _next_url(str(form.get("next", "")) or None, context)
    pending = request.cookies.get(_PENDING_COOKIE)
    outcome = service.second_step(
        db,
        tenant,
        pending,
        code=str(form.get("code", ""))[:32],
        enrolment_code=str(form.get("enrolment_code", ""))[:32],
        remember=bool(form.get("remember")),
        admission_permission=admission,
        previous_token=request.cookies.get(session.cookie_name),
        client_address=address,
        user_agent=agent,
    )
    if outcome.result == "restart":
        page = _page(request, context, next_url, _STEP_ERRORS["restart"])
        _drop_path_cookie(page, context, _PENDING_COOKIE)
        return page
    if outcome.pending is not None:
        page = _step_page(
            request, next_url, service.pending_step(db, tenant, outcome.pending)
        )
        _set_path_cookie(
            page, request, context, _PENDING_COOKIE, outcome.pending, _PENDING_SECONDS
        )
        return page
    if outcome.token is None:
        return _step_page(
            request,
            next_url,
            service.pending_step(db, tenant, pending),
            error=_STEP_ERRORS[outcome.result],
        )
    response: HTMLResponse | RedirectResponse
    if outcome.recovery_codes:
        response = _step_page(request, next_url, None, codes=outcome.recovery_codes)
    else:
        response = RedirectResponse(url=next_url, status_code=303)
    left = sessions.seconds_left(outcome.token)
    _session_cookie(response, request, session, outcome.token, left)
    _drop_path_cookie(response, context, _PENDING_COOKIE)
    if outcome.device is not None:
        days = resolve(db, second_factor.DEVICE_DAYS, tenant_id=tenant.id)
        _set_path_cookie(
            response,
            request,
            context,
            _DEVICE_COOKIE,
            outcome.device,
            days * 24 * 3600,
        )
    _remember_browser(response, request, db, tenant, outcome.account)
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _forgot_page(
    request: Request, *, message: str | None = None, status: int = 200
) -> HTMLResponse:
    response = render(request, _FORGOT_TEMPLATE, {"message": message})
    response.status_code = status
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _submit_forgot(
    request: Request,
    context: SurfaceContext,
    form: FormData,
    db: Session,
    tenant: Tenant,
) -> HTMLResponse:
    email = str(form.get("username", "")).strip()
    if not email:
        return _forgot_page(request, message=_REQUIRED_ERROR)
    # Counted as a sign-in attempt, so nobody can flood a mailbox.
    attempt = count_attempt(request, db, tenant, email)
    if attempt.verdict is not Verdict.GO_ON:
        if attempt.verdict is Verdict.UNAVAILABLE:
            return _forgot_page(request, message=_UNAVAILABLE_ERROR, status=503)
        if attempt.verdict is Verdict.WAIT:
            return _forgot_page(request, message=_TOO_MANY_ERROR, status=429)
        return _forgot_page(request, message=_LINK_SENT)
    service.request_password_reset(
        db,
        tenant,
        email,
        sign_in_url=account_links.login_url(request, context.login_path or ""),
    )
    return _forgot_page(request, message=_LINK_SENT)


def continue_after_provider(
    request: Request,
    db: Session,
    tenant: Tenant,
    party_id: UUID,
    binding_id: UUID,
    *,
    next_url: str | None = None,
) -> RedirectResponse | None:
    """What an outside provider's callback returns once it has proved
    `party_id`: on to their code (or, with none, its set-up) on the sign-in
    page. Never a session from the provider alone. None: not let in."""
    context = _context(request)
    result = service.proven_sign_in(
        db,
        tenant,
        party_id,
        binding_id=binding_id,
        admission_permission=_admission_permission(request, context),
    )
    if result is None:
        return None
    target = _next_url(next_url, context)
    pending = service.pending_sign_in(db, tenant, result)
    response = RedirectResponse(
        url=f"{context.login_path}?next={quote(target, safe='')}", status_code=303
    )
    _set_path_cookie(
        response, request, context, _PENDING_COOKIE, pending, _PENDING_SECONDS
    )
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _own_session(request: Request, db: Session, tenant: Tenant) -> AuthSession | None:
    token = request.cookies.get(current_session_policy(request).cookie_name)
    return sessions.find(db, tenant_id=tenant.id, token=token) if token else None


def set_up_second_step(
    request: Request, db: Session, tenant: Tenant, party_id: UUID
) -> RedirectResponse:
    """For somebody signed in who has just shown their password and needs no
    second step: the sign-in page's own enrolment, asked for by them (the caller
    checks both). A password alone proves too little, so it asks a second proof
    too (a code mailed to the sign-in address, or an enrolment code), and it
    replaces no step that is already there."""
    context = _context(request)
    second_factor.mail_code(db, tenant_id=tenant.id, party_id=party_id)
    began_with = _own_session(request, db, tenant)
    pending = second_factor.issue_ticket(
        db,
        tenant_id=tenant.id,
        party_id=party_id,
        kind=second_factor.Ticket.ENROL,
        # the session made after the set-up began as this one did
        binding_id=began_with.external_identity_binding_id if began_with else None,
    )
    response = RedirectResponse(url=context.login_path or "/", status_code=303)
    _set_path_cookie(
        response, request, context, _PENDING_COOKIE, pending, _PENDING_SECONDS
    )
    response.headers["Cache-Control"] = _NO_STORE
    return response


def _submit_password(
    request: Request,
    context: SurfaceContext,
    form: FormData,
    db: Session,
    tenant: Tenant,
) -> HTMLResponse | RedirectResponse:
    link = str(form.get("link", ""))[:128]
    password = str(form.get("password", ""))
    if password != str(form.get("confirm", "")):
        return _password_page(request, link=link, error="The passwords differ")
    try:
        done = service.set_password(db, tenant, link, password)
    except ValueError as error:
        return _password_page(request, link=link, error=str(error))
    if not done:
        return _password_page(request, error=_LINK_ERROR)
    response = RedirectResponse(url=context.login_path or "", status_code=303)
    response.headers["Cache-Control"] = _NO_STORE
    return response


# The sign-in that can carry out the second step: where this route is served,
# the step is demanded of every session (`second_factor.composed`).
setattr(login_submit, second_factor.STEP_PAGES_ATTR, True)


@router.post("/session/renew", response_model=None, name="renew_session")
def renew_session(
    request: Request,
    party: Party = Depends(require_web_party),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    """The answer `dotmac-ui`'s sign-in renewal expects: 204 and the end."""
    session = current_session_policy(request)
    token = request.cookies.get(session.cookie_name)
    renewed = sessions.renew(db, tenant_id=tenant.id, token=token) if token else None
    if renewed is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    new, end = renewed
    response = Response(status_code=204)
    _session_cookie(
        response, request, session, new, max(0, int(end.timestamp() - time.time()))
    )
    response.headers["X-Session-Expires-At"] = str(int(end.timestamp()))
    response.headers["Cache-Control"] = _NO_STORE
    return response


@router.post("/logout", response_model=None, name="logout")
def logout(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> RedirectResponse:
    context = _context(request)
    session = current_session_policy(request)
    address, agent = _evidence(request)
    service.sign_out(
        db,
        tenant,
        request.cookies.get(session.cookie_name),
        client_address=address,
        user_agent=agent,
    )
    destination = context.login_path or ""
    response = RedirectResponse(url=destination, status_code=303)
    response.delete_cookie(session.cookie_name, path=session.cookie_path)
    # The shell's sign-out control is `hx-post` with `hx-swap="none"`: without
    # this header htmx follows the redirect in the background and the page stays.
    response.headers["HX-Redirect"] = destination
    response.headers["Cache-Control"] = _NO_STORE
    return response


__all__ = ["router", "static_dir", "template_dir"]
