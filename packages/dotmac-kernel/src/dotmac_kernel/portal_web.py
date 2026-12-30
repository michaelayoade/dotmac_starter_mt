"""A portal's sign-in pages and the module that composes them.

    portal_signin_module("customer", facet="customer_portal")

The assembly mounts that facet with ``accepted_audiences=("customer",)``, the
tenant cookie provider, a session cookie named ``portal_auth.cookie_name`` on the
facet's prefix, admission ``portal_auth.admission_right`` and, as entry routes,
``login_page``, ``login_submit`` and ``logout`` of this module.

The invitation, the password link, the forgotten password and an outside
provider all use those two sign-in addresses, so nothing else is open before
authentication.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData
from starlette.routing import NoMatchFound

from dotmac_kernel import (
    address_confirmation,
    external_sign_in,
    known_browser,
    portal_auth,
    portal_second_factor,
)
from dotmac_kernel.branding import get_request_branding
from dotmac_kernel.config import settings
from dotmac_kernel.delivery_dispatch import require_secret_key
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import LISTS_DOMAIN, PORTAL_OPEN
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    account_attempt_succeeded,
    account_attempt_wait,
    account_wide_over_limit,
)
from dotmac_kernel.models import PortalAccess, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.open_pages import counts_sign_in
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.portal_switch import refuse_shut
from dotmac_kernel.security import verify_password
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.signin_limits import account_numbers
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import (
    TENANT_COOKIE_AUTHENTICATION,
    is_secure_request,
    require_web_party,
    safe_next_url,
)
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    LocalizedText,
    SurfaceContext,
    TemplateRef,
    WebFacetMount,
    WebPage,
    WebRouteRef,
    WebSurfaceContribution,
    WebSurfaceError,
    current_session_policy,
    qualified_route_name,
)

_GENERIC = "Invalid email or password"
_WAIT = "Too many sign-in attempts. Try again later."
_UNAVAILABLE = "Sign-in is unavailable. Try again shortly."
_SENT = "If that account exists, a link is on its way"
_LINK = "This link no longer works"
_LENGTHS = (8, 256)
_CODE = "That code was not accepted"
#: Where each portal is mounted unless the app says otherwise.
PREFIXES = {"customer": "/portal", "reseller": "/reseller", "installer": "/installer"}


async def _read_form(request: Request) -> FormData:
    return await request.form()


def _context(request: Request) -> SurfaceContext:
    context = getattr(request.state, "surface_context", None)
    if not isinstance(context, SurfaceContext) or not context.login_path:
        raise WebSurfaceError("portal sign-in was mounted without a composed facet")
    return context


def _page(
    request: Request, template: str, status: int = 200, **values: object
) -> HTMLResponse:
    response = render(request, f"portal_signin/{template}.html", dict(values))
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _login_url(request: Request) -> str:
    url = str(request.base_url).rstrip("/") + (_context(request).login_path or "")
    if settings.is_production and url.startswith("http://"):
        url = "https://" + url.removeprefix("http://")
    return url


def _counted_as(audience: str, email: str) -> str:
    return f"{audience}:{email.strip().lower()[:320]}"


def _allowed(
    request: Request, db: Session, tenant: Tenant, audience: str, email: str
) -> int:
    """0 go on, 429 wait, 503 cannot count. Counted whether or not the account
    exists."""
    account = _counted_as(audience, email)
    try:
        tries, seconds = account_numbers(db, tenant.id)
        if account_attempt_wait(request, account, tries=tries, seconds=seconds):
            return 429
        name = known_browser.account_name(str(tenant.id), account)
        return 429 if account_wide_over_limit(request, name) else 0
    except AccountAttemptUnavailable:
        return 503


def _set_cookie(request: Request, response: Response, token: str, seconds: int) -> None:
    session = current_session_policy(request)
    response.set_cookie(
        key=session.cookie_name,
        value=token,
        httponly=True,
        secure=is_secure_request(request)
        or (settings.is_production and session.secure_in_production),
        samesite=session.same_site,
        path=session.cookie_path,
        max_age=seconds,
    )
    response.headers["Cache-Control"] = "no-store"


def _signed_in(
    request: Request,
    db: Session,
    access: PortalAccess,
    next_url: str,
    *,
    second_step: bool = False,
) -> RedirectResponse:
    token, seconds = portal_auth.new_session(
        db,
        access,
        user_agent=request.headers.get("user-agent"),
        second_step_at=datetime.now(UTC) if second_step else None,
    )
    response = RedirectResponse(url=next_url, status_code=303)
    _set_cookie(request, response, token, seconds)
    return response


def _step_page(
    request: Request,
    db: Session,
    access: PortalAccess,
    pending: str,
    next_url: str,
    error: str | None = None,
) -> HTMLResponse:
    enrol = not portal_second_factor.enrolled(db, access)
    return _page(
        request,
        "second_step",
        pending=pending,
        next_url=next_url,
        secret=portal_second_factor.secret_to_show(db, access) if enrol else "",
        error=error,
    )


def _after_password(
    request: Request, db: Session, access: PortalAccess, next_url: str
) -> Response:
    """The password (or an outside provider) was right."""
    if not portal_second_factor.needed(db, access):
        return _signed_in(request, db, access, next_url)
    pending = portal_second_factor.pending(db, access)
    if not portal_second_factor.enrolled(db, access):
        portal_second_factor.mail_code(db, access)
    return _step_page(request, db, access, pending, next_url)


def _router(audience: str) -> APIRouter:
    def shut(request: Request, db: Session = Depends(get_db)) -> None:
        refuse_shut(request, db, (audience,))

    router = APIRouter(tags=["web"], dependencies=[Depends(shut)])
    ours = portal_auth.cookie_name(audience)

    def checked(request: Request) -> SurfaceContext:
        if current_session_policy(request).cookie_name != ours:
            raise WebSurfaceError(f"the {audience} portal's session cookie is {ours}")
        return _context(request)

    def landing(request: Request, next_url: str | None) -> str:
        context = checked(request)
        return safe_next_url(
            next_url,
            default=context.landing_path or context.url_prefix or "/",
            allowed_prefix=context.url_prefix or None,
        )

    def sign_in_page(
        request: Request,
        db: Session,
        next_url: str,
        error: str | None = None,
        status: int = 200,
    ) -> HTMLResponse:
        return _page(
            request,
            "login",
            status,
            next_url=next_url,
            error=error,
            providers=external_sign_in.providers_for(
                request,
                db,
                request.state.tenant.id,
                audience=audience,
                path=_context(request).login_path or "/",
            ),
        )

    @router.get("/login", response_model=None, name="login_page")
    def login_page(
        request: Request,
        next: str | None = None,
        choose: str | None = None,
        forgot: str | None = None,
        provider: str | None = None,
        code: str | None = None,
        state: str | None = None,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> Response:
        context = checked(request)
        get_request_branding(request, db)
        next_url = landing(request, next)
        if choose:
            return _page(request, "password", link="", error=None)
        if forgot:
            return _page(request, "forgot", message=None)
        if provider:
            started = external_sign_in.start(
                request,
                db,
                tenant,
                audience=audience,
                code=provider,
                path=context.login_path or "/",
            )
            return started or sign_in_page(request, db, next_url, _UNAVAILABLE)
        if code and state:
            found = external_sign_in.finish(
                request,
                db,
                tenant,
                audience=audience,
                code=code,
                state=state,
                path=context.login_path or "/",
            )
            access = found and portal_auth.access_of_party(
                db, tenant_id=tenant.id, audience=audience, party_id=found.party.id
            )
            response: Response = (
                _after_password(request, db, access, next_url)
                if access
                else sign_in_page(request, db, next_url, _GENERIC)
            )
            response.delete_cookie(
                external_sign_in.STATE_COOKIE, path=context.login_path or "/"
            )
            return response
        return sign_in_page(request, db, next_url)

    @router.post("/login", response_model=None, name="login_submit")
    @counts_sign_in
    def login_submit(
        request: Request,
        form: FormData = Depends(_read_form),
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> Response:
        context = checked(request)
        get_request_branding(request, db)
        next_url = landing(request, str(form.get("next", "")) or None)
        if "link" in form:
            link = str(form.get("link", ""))[:128]
            password = str(form.get("password", ""))
            low, high = _LENGTHS
            error = None
            if password != str(form.get("confirm", "")):
                error = "The passwords differ"
            elif not low <= len(password) <= high:
                error = f"A password needs {low} to {high} characters"
            if error:
                return _page(request, "password", link=link, error=error)
            if not portal_auth.set_password(
                db, tenant, audience=audience, link=link, password=password
            ):
                return _page(request, "password", link="", error=_LINK)
            return RedirectResponse(url=context.login_path or "/", status_code=303)
        if "pending" in form:
            pending = str(form.get("pending", ""))[:128]
            waiting = portal_second_factor.waiting(
                db, tenant_id=tenant.id, audience=audience, value=pending
            )
            if waiting is None:
                return sign_in_page(request, db, next_url, _GENERIC)
            code = str(form.get("code", ""))[:32]
            if portal_second_factor.enrolled(db, waiting):
                if not portal_second_factor.check(db, waiting, code):
                    return _step_page(request, db, waiting, pending, next_url, _CODE)
                portal_second_factor.spend(db, waiting)
                return _signed_in(request, db, waiting, next_url, second_step=True)
            codes = portal_second_factor.confirm(
                db,
                waiting,
                code=code,
                enrolment_code=str(form.get("enrolment_code", ""))[:32],
            )
            if codes is None:
                return _step_page(request, db, waiting, pending, next_url, _CODE)
            portal_second_factor.spend(db, waiting)
            done = _signed_in(request, db, waiting, next_url, second_step=True)
            shown = _page(request, "codes", codes=codes, next_url=next_url)
            shown.raw_headers.extend(
                h for h in done.raw_headers if h[0] == b"set-cookie"
            )
            return shown
        email = str(form.get("username", "")).strip()
        limited = _allowed(request, db, tenant, audience, email)
        if "forgot" in form:
            if limited:
                return _page(
                    request,
                    "forgot",
                    limited,
                    message=_WAIT if limited == 429 else _UNAVAILABLE,
                )
            require_secret_key(tenant.id)  # the same for every address
            found = portal_auth.access_for(
                db, tenant_id=tenant.id, audience=audience, email=email
            )
            if found:
                portal_auth.send_link(
                    db,
                    found[0],
                    sign_in_url=_login_url(request),
                    invitation=False,
                )
            return _page(request, "forgot", message=_SENT)
        if limited:
            message = _WAIT if limited == 429 else _UNAVAILABLE
            return sign_in_page(request, db, next_url, message, limited)
        access = portal_auth.check_password(
            db,
            tenant_id=tenant.id,
            audience=audience,
            email=email,
            password=str(form.get("password", "")),
        )
        if access is None:
            return sign_in_page(request, db, next_url, _GENERIC)
        account_attempt_succeeded(request, _counted_as(audience, email))
        return _after_password(request, db, access, next_url)

    @router.post("/logout", response_model=None, name="logout")
    def logout(
        request: Request,
        form: FormData = Depends(_read_form),
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> RedirectResponse:
        context = checked(request)
        session = current_session_policy(request)
        token = request.cookies.get(session.cookie_name)
        if token:
            portal_auth.sign_out(db, tenant_id=tenant.id, token=token)
        response = RedirectResponse(url=context.login_path or "/", status_code=303)
        response.delete_cookie(session.cookie_name, path=session.cookie_path)
        return response

    def own(request: Request, db: Session, tenant: Tenant, person: object) -> tuple:
        """The signed-in person of this portal and their access."""
        checked(request)
        if not isinstance(person, SignedInPerson) or person.audience != audience:
            raise ForbiddenError("This portal is not for you.")
        access = portal_auth.access_of_party(
            db, tenant_id=tenant.id, audience=audience, party_id=person.id
        )
        if access is None:
            raise ForbiddenError("This portal is not for you.")
        return person, access

    def account(
        request: Request,
        db: Session,
        person: SignedInPerson,
        access: PortalAccess,
        *,
        error: str | None = None,
        secret: str = "",
        codes: list[str] | None = None,
        sent: str = "",
        notice: str = "",
    ) -> HTMLResponse:
        get_request_branding(request, db)
        context = _context(request)
        prefix = context.url_prefix or ""
        return _page(
            request,
            "account",
            devices=portal_auth.own_sessions(db, access),
            here=person.session_ref,
            enrolled=portal_second_factor.enrolled(db, access),
            compulsory=portal_second_factor.required(db, access),
            secret=secret,
            codes=codes,
            error=error,
            confirms=address_confirmation.available(),
            sent=sent,
            notice=notice,
            home_url=prefix or "/",
            account_url=f"{prefix}/account",
            logout_url=f"{prefix}/logout",
        )

    @router.get("/account", response_model=None, name="account_page")
    def account_page(
        request: Request,
        person: object = Depends(require_web_party),
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> HTMLResponse:
        return account(request, db, *own(request, db, tenant, person))

    @router.post("/account", response_model=None, name="account_submit")
    def account_submit(
        request: Request,
        form: FormData = Depends(_read_form),
        person: object = Depends(require_web_party),
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> Response:
        signed, access = own(request, db, tenant, person)
        current = UUID(signed.session_ref)
        action = str(form.get("action", ""))
        code = str(form.get("code", ""))[:32]
        if action == "end":
            try:
                chosen = UUID(str(form.get("session", "")))
            except ValueError:
                raise ForbiddenError("No such device.") from None
            portal_auth.end_sessions(db, access, session_id=chosen)
        elif action == "end_others":
            portal_auth.end_sessions(db, access, keep=current)
        elif action == "enrol":
            password = str(form.get("password", ""))[:1024]
            if _allowed(request, db, tenant, audience, signed.email or "") or not (
                access.password_hash and verify_password(password, access.password_hash)
            ):
                return account(
                    request, db, signed, access, error="Password not accepted"
                )
            account_attempt_succeeded(
                request, _counted_as(audience, signed.email or "")
            )
            if portal_second_factor.enrolled(db, access):
                return account(request, db, signed, access)
            secret = portal_second_factor.secret_to_show(db, access)
            portal_second_factor.mail_code(db, access)
            return account(request, db, signed, access, secret=secret)
        elif action == "confirm":
            codes = portal_second_factor.confirm(
                db,
                access,
                code=code,
                enrolment_code=str(form.get("enrolment_code", ""))[:32],
            )
            if codes is None:
                return account(
                    request,
                    db,
                    signed,
                    access,
                    error=_CODE,
                    secret=""
                    if portal_second_factor.enrolled(db, access)
                    else portal_second_factor.secret_to_show(db, access),
                )
            # This browser proved the step; every other signs in again.
            portal_auth.mark_second_step(db, access, current)
            portal_auth.end_sessions(db, access, keep=current)
            return account(request, db, signed, access, codes=codes)
        elif action == "address_send" and address_confirmation.available():
            # A borrowed session adds no address: the password, or the second
            # step's code, again.
            password = str(form.get("password", ""))[:1024]
            if _allowed(request, db, tenant, audience, signed.email or "") or not (
                (access.password_hash and password)
                and verify_password(password, access.password_hash)
                or portal_second_factor.enrolled(db, access)
                and portal_second_factor.check(db, access, code)
            ):
                return account(
                    request, db, signed, access, error="Password not accepted"
                )
            try:
                sent = address_confirmation.send(
                    db,
                    request,
                    tenant_id=tenant.id,
                    party_id=access.party_id,
                    channel=str(form.get("channel", "")),
                    address=str(form.get("address", ""))[:320],
                )
            except address_confirmation.AddressRefused as refused:
                return account(request, db, signed, access, error=str(refused))
            return account(request, db, signed, access, sent=sent)
        elif action == "address_code" and address_confirmation.available():
            right = address_confirmation.take(
                db,
                tenant_id=tenant.id,
                party_id=access.party_id,
                sent=str(form.get("sent", ""))[:40],
                code=code,
            )
            if not right:
                sent = str(form.get("sent", ""))[:40]
                return account(request, db, signed, access, error=_CODE, sent=sent)
            return account(request, db, signed, access, notice="Address confirmed")
        elif action == "off":
            if portal_second_factor.required(db, access):
                raise ForbiddenError("The second sign-in step is compulsory here.")
            if not portal_second_factor.check(db, access, code):
                return account(request, db, signed, access, error=_CODE)
            portal_second_factor.reset(db, access)
        return RedirectResponse(
            url=f"{_context(request).url_prefix or ''}/account", status_code=303
        )

    @router.post("/session/renew", response_model=None, name="renew")
    def renew(
        request: Request,
        person: object = Depends(require_web_party),
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
    ) -> Response:
        own(request, db, tenant, person)
        token = request.cookies.get(current_session_policy(request).cookie_name)
        renewed = token and portal_auth.renew(db, tenant_id=tenant.id, token=token)
        response = Response(status_code=204 if renewed else 401)
        if renewed:
            _set_cookie(request, response, *renewed)
            ends = int(datetime.now(UTC).timestamp()) + renewed[1]
            response.headers["X-Session-Expires-At"] = str(ends)
        return response

    return router


def portal_signin_module(audience: str, *, facet: str) -> ModuleManifest:
    if audience not in portal_auth.PORTAL_AUDIENCES:
        raise ValueError(f"a portal is for one of {portal_auth.PORTAL_AUDIENCES}")
    title = LocalizedText(f"portal_{audience}.sign_in", "Sign in")
    account = LocalizedText(f"portal_{audience}.account", "My devices")
    opening = LocalizedText(f"portal_{audience}.opening", "Portal")
    manage = f"portal_signin_{audience}.manage"
    switch = PORTAL_OPEN[audience]
    named = LocalizedText(f"portal_{audience}.switch", switch.label or switch.key)
    return ModuleManifest(
        code=f"portal_signin_{audience}",
        settings_pages=(
            SettingsPageSpec(
                code=f"portal_{audience}",
                title=named,
                group=f"portal_{audience}",
                fields=(
                    SettingsField(
                        LISTS_DOMAIN, switch.key, "switch", section="opening"
                    ),
                ),
                sections=(SettingsSection("opening", opening),),
                read=manage,
                manage=manage,
            ),
        ),
        settings_groups=(SettingsGroup(f"portal_{audience}", named, order=90),),
        version="0.1.0",
        permissions=(
            PermissionSpec(
                code=portal_auth.admission_right(audience),
                description=f"Enter the {audience} portal.",
                default_roles=(portal_auth.admission_right(audience),),
                audience=audience,
            ),
            PermissionSpec(
                code=manage,
                description=f"Open or shut the {audience} portal.",
                default_roles=("admin",),
            ),
        ),
        words=(title, account, opening, named),
        web_surfaces=(
            WebSurfaceContribution(
                code=portal_auth.PORTAL_SIGNIN_SURFACE,
                facet=facet,
                audience=audience,
                routers=(_router(audience),),
                pages=(
                    WebPage("login_page", title),
                    WebPage("account_page", account),
                ),
                supported_ui_contract_versions=frozenset({1}),
            ),
        ),
    )


def account_path(request: Request, audience: str) -> str | None:
    """The account page of this portal, from any page of its facet; ``None``
    where the app composes no portal sign-in."""
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", None)
    if not facet:
        return None
    name = qualified_route_name(
        facet,
        f"portal_signin_{audience}",
        portal_auth.PORTAL_SIGNIN_SURFACE,
        "account_page",
    )
    try:
        return str(request.url_for(name).path)
    except NoMatchFound:
        return None


def portal_mount(
    audience: str, *, prefix: str | None = None, shell: str = "layouts/portal.html"
) -> tuple[WebFacetMount, AuthenticationProfileBinding]:
    """The facet and the sign-in profile an app mounts for one portal, to go
    with ``portal_signin_module(audience, facet=f"{audience}_portal")`` and the
    portal's own pages. The default shell is a plain one of the kernel's; an app
    with a portal module passes that module's shell."""
    if audience not in portal_auth.PORTAL_AUDIENCES:
        raise ValueError(f"a portal is for one of {portal_auth.PORTAL_AUDIENCES}")
    at = prefix or PREFIXES[audience]

    def ref(name: str) -> WebRouteRef:
        return WebRouteRef(f"portal_signin_{audience}", "portal_signin", name)

    profile = f"{audience}_session"
    return (
        WebFacetMount(
            code=f"{audience}_portal",
            url_prefix=at,
            shell=TemplateRef(shell),
            authentication_profile=profile,
            admission_permission=portal_auth.admission_right(audience),
            accepted_audiences=(audience,),
            entry_routes=(ref("login_page"), ref("login_submit"), ref("logout")),
            login_route=ref("login_page"),
            logout_route=ref("logout"),
        ),
        AuthenticationProfileBinding(
            code=profile,
            provider=TENANT_COOKIE_AUTHENTICATION,
            session=BrowserSessionPolicy(
                cookie_name=portal_auth.cookie_name(audience), cookie_path=at
            ),
            security_plane=BrowserSecurityPlane.TENANT,
        ),
    )


__all__ = ["PREFIXES", "account_path", "portal_mount", "portal_signin_module"]
