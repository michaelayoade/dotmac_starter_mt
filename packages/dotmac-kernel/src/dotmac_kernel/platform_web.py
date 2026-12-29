"""The PLATFORM administration surface (module control-plane directive step 6).

The second administrative plane, and deliberately not part of the tenant portal:

- `/admin/*` is TENANT administration — a tenant admin managing their own
  tenant, authenticated by a tenant session cookie.
- `/platform/*` is PLATFORM administration — the operator of the deployment
  managing modules, feature flags and tenant entitlements, authenticated by a
  platform session cookie whose token carries a different audience entirely.

The planes never share a guard, a cookie, or a layout. A tenant admin cannot
reach this surface by any route, because `authenticate_platform_request`
validates a token audience `PlatformAdmin` sessions alone can hold — and the
surface 404s outright off the platform host, so it does not appear to exist on a
tenant's domain.

## Why this lives in the kernel

Everything it administers is kernel-owned: the module registry, the flag
catalogue and its overrides, the capability catalogue and the entitlement grant
store. An assembly-side platform UI would have to import all of it and would
re-implement the same screens in every product. The tenant portal is the
opposite case — its screens are the assembly's features — which is why that one
is composed from feature `web_routers` and this one is not.

## It is the operable half of steps 4 and 5

`require_capability` and the flag evaluator both read state that, until now,
only SQL could write. That is the gap this closes: granting a tenant a
capability, turning a flag on for one tenant, and pulling a kill switch are
operator actions, and an operator should not need a database console to take
them.

Every mutation here is audited and CSRF-bridged exactly like the tenant portal's
— `hx-post`, never a bare form.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_kernel import (
    connections,
    given_up,
    known_browser,
    module_absence,
    module_choice,
    platform_second_factor,
    sessions,
)
from dotmac_kernel.app_health import (
    DEPLOYMENT,
    HealthContext,
    declared_tenancy,
    health_sections,
    read_deployment_sections,
)
from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.capabilities import active_capabilities
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.entitlements import TenantEntitlementGrant, grant_entitlement
from dotmac_kernel.exceptions import NotFoundError, UnauthorizedError
from dotmac_kernel.flag_models import FeatureFlagOverride
from dotmac_kernel.flags import active_flags
from dotmac_kernel.messaging.handlers import EVENT_HANDLERS_PROVIDER_KEY
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    account_attempt_succeeded,
    account_attempt_wait,
    account_wide_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.monitoring.screen import monitoring_checks, monitoring_values
from dotmac_kernel.page_addresses import APP_ADDRESS, checked_address
from dotmac_kernel.person_sealed import PersonSecretError
from dotmac_kernel.platform_auth import (
    PLATFORM_COOKIE,
    PLATFORM_COOKIE_AUTHENTICATION,
    PLATFORM_LOGIN_PATH,
    browser_stamp,
    check_password,
    issue_session,
    refuse_unchecked,
    require_platform_host,
    require_platform_web_auth,
)
from dotmac_kernel.platform_auth import (
    logout as revoke_platform_session,
)
from dotmac_kernel.platform_auth import (
    renew as renew_platform_session,
)
from dotmac_kernel.second_factor import Ticket
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import is_secure_request
from dotmac_kernel.web_surfaces import (
    BrowserSessionPolicy,
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
    WebSurfaceError,
    current_session_policy,
    surface_path,
)

_LOG = logging.getLogger(__name__)

router = APIRouter(tags=["platform-web"])

LOGIN_PATH = PLATFORM_LOGIN_PATH


def _session_policy(request: Request) -> BrowserSessionPolicy:
    try:
        return current_session_policy(request)
    except WebSurfaceError:
        return BrowserSessionPolicy(
            cookie_name=PLATFORM_COOKIE, cookie_path="/platform"
        )


# ── Login / logout ──────────────────────────────────────────────────────────


#: The pending sign-in between password and second step.
_PENDING_COOKIE = "platform_second_step"
_STEP_ERRORS = {
    "refused": "That code was not accepted",
    "locked": "Too many sign-in attempts. Try again later.",
    "unavailable": "Your code cannot be checked. Ask for a reset.",
}


def _secure(request: Request) -> bool:
    return is_secure_request(request) or settings.is_production


def _login_page(request: Request, error: str | None) -> HTMLResponse:
    return render(request, "platform/login.html", {"error": error})


def _step_page(
    request: Request,
    db: Session,
    pending: str,
    *,
    error: str | None = None,
    codes: tuple[str, ...] = (),
) -> HTMLResponse | None:
    """The second step's page for a pending sign-in, or None when it lapsed."""
    step = platform_second_factor.ticket(
        db, pending, (Ticket.CODE, Ticket.ENROL, Ticket.REENROL)
    )
    if step is None and not codes:
        return None
    secret, uri, wants_code = None, None, False
    if step is not None and step.kind != Ticket.CODE.value:
        try:
            secret = platform_second_factor.enrolment_secret(db, step)
        except PersonSecretError:
            error = _STEP_ERRORS["unavailable"]
        wants_code = step.kind == Ticket.ENROL.value
    if secret:
        uri = f"otpauth://totp/Platform?secret={secret}&issuer=Platform"
    response = render(
        request,
        "platform/second_step.html",
        {
            "error": error,
            "codes": codes,
            "code_only": step is not None and step.kind == Ticket.CODE.value,
            "secret": secret,
            "uri": uri,
            "wants_enrolment_code": wants_code,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _set_pending(response: Response, request: Request, value: str) -> None:
    response.set_cookie(
        key=_PENDING_COOKIE,
        value=value,
        httponly=True,
        secure=_secure(request),
        samesite="lax",
        path=_session_policy(request).cookie_path,
        max_age=10 * 60,
    )


def _drop_pending(response: Response, request: Request) -> None:
    response.delete_cookie(_PENDING_COOKIE, path=_session_policy(request).cookie_path)


def _session_cookie(response: Response, request: Request, token: str) -> None:
    session = _session_policy(request)
    response.set_cookie(
        key=session.cookie_name,
        value=token,
        httponly=session.http_only,
        secure=is_secure_request(request)
        or (settings.is_production and session.secure_in_production),
        samesite=session.same_site,
        path=session.cookie_path,
        max_age=sessions.seconds_left(token),
    )


@router.get("/login", name="login_form")
def login_form(
    request: Request,
    restart: str | None = None,
    db: Session = Depends(get_platform_db),
    _host: None = Depends(require_platform_host),
) -> HTMLResponse:
    pending = request.cookies.get(_PENDING_COOKIE)
    if pending and not restart:
        page = _step_page(request, db, pending)
        if page is not None:
            return page
    page = _login_page(request, None)
    if pending:
        _drop_pending(page, request)
    return page


@router.post("/session/renew", response_model=None, name="renew_session")
def renew_session(
    request: Request,
    db: Session = Depends(get_platform_db),
    _admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> Response:
    """204 and the session's end, as `dotmac-ui`'s sign-in renewal expects."""
    token = request.cookies.get(_session_policy(request).cookie_name)
    renewed = renew_platform_session(db, token=token or "")
    if renewed is None:
        return Response(status_code=401)
    new, end = renewed
    response = Response(status_code=204)
    _session_cookie(response, request, new)
    response.headers["X-Session-Expires-At"] = str(int(end.timestamp()))
    response.headers["Cache-Control"] = "no-store"
    return response


def _submit_step(
    request: Request, db: Session, form: FormData
) -> HTMLResponse | RedirectResponse:
    pending = request.cookies.get(_PENDING_COOKIE) or ""
    step = platform_second_factor.ticket(
        db, pending, (Ticket.CODE, Ticket.ENROL, Ticket.REENROL)
    )
    if step is None:
        page = _login_page(request, "Sign in again")
        _drop_pending(page, request)
        return page
    admin_id = step.admin_id
    code = str(form.get("code", ""))[:32]
    codes: tuple[str, ...] = ()
    failure: str | None = None
    if step.kind == Ticket.CODE.value:
        checked = platform_second_factor.check(db, admin_id, code)
        if not checked.ok:
            failure = (
                "unavailable" if checked.result == "unopenable" else checked.result
            )
        elif not platform_second_factor.spend(db, step):
            failure = "refused"
        elif checked.result == "recovery":
            # A lost phone: enrol a new one now; the old one stays until then.
            again = platform_second_factor.issue_ticket(db, admin_id, Ticket.REENROL)
            page = _step_page(request, db, again)
            assert page is not None
            _set_pending(page, request, again)
            return page
    else:
        confirmed = platform_second_factor.confirm_enrolment(
            db, step, code=code, enrolment_code=str(form.get("enrolment_code", ""))[:32]
        )
        if isinstance(confirmed, list):
            codes = tuple(confirmed)
            write_platform_audit_event(
                db,
                actor_admin_id=admin_id,
                action="second_step.enrolled",
                entity_type="platform_admin",
                entity_id=str(admin_id),
            )
        else:
            failure = (
                "unavailable" if confirmed.result == "unopenable" else confirmed.result
            )
    if failure:
        # Answered, not raised: the count of wrong codes must commit.
        page = _step_page(request, db, pending, error=_STEP_ERRORS[failure])
        return page if page is not None else _login_page(request, "Sign in again")
    token, _end = issue_session(db, admin_id=admin_id)
    response: HTMLResponse | RedirectResponse
    if codes:
        shown = _step_page(request, db, "", codes=codes)
        assert shown is not None
        response = shown
    else:
        destination = surface_path(request, "inventory")
        response = RedirectResponse(url=destination, status_code=302)
    _session_cookie(response, request, token)
    _drop_pending(response, request)
    return response


async def _read_form(request: Request) -> FormData:
    """Read the form in a dependency so the handler itself can be a plain `def`
    (run in a worker thread) and never block the event loop on database work."""
    return await request.form()


@router.post("/login", response_model=None, name="login_submit")
def login_submit(
    request: Request,
    db: Session = Depends(get_platform_db),
    _host: None = Depends(require_platform_host),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    """Reads the form from the REQUEST rather than declaring `Form(...)` params.

    FastAPI's `Form()` calls `ensure_multipart_is_installed()` when the route is
    DEFINED, and the kernel deliberately does not depend on `python-multipart`
    (its pyproject calls form parsing an assembly concern). Declaring `Form()`
    here would therefore break `import dotmac_kernel` for every clean consumer —
    caught by `scripts/consumer_boot_check.sh`. The tenant portal's `web.py`
    routes read the form the same way, for the same reason.
    """
    form = request_form
    if "step" in form:
        return _submit_step(request, db, form)
    email = str(form.get("email", ""))
    password = str(form.get("password", ""))
    account = email.strip().lower()[:320]
    # One account from one address, then the account from any address; counted
    # whether or not the account exists, so no answer says whether it does.
    over = False
    try:
        wait = account_attempt_wait(request, account)
        if not wait:
            over = account_wide_over_limit(
                request, known_browser.account_name("platform", account)
            )
    except AccountAttemptUnavailable:
        page = render(
            request,
            "platform/login.html",
            {"error": "Sign-in is unavailable. Try again shortly."},
        )
        page.status_code, page.headers["Retry-After"] = 503, "5"
        return page
    if wait:
        page = render(
            request,
            "platform/login.html",
            {"error": "Too many sign-in attempts. Try again later."},
        )
        page.status_code, page.headers["Retry-After"] = 429, str(wait)
        return page
    if over:
        try:
            admitted = known_browser.admitted_over_the_wide_limit(
                request,
                scope="platform",
                account=account,
                stamp=browser_stamp(db, email=email),
            )
        except AccountAttemptUnavailable:
            page = render(
                request,
                "platform/login.html",
                {"error": "Sign-in is unavailable. Try again shortly."},
            )
            page.status_code, page.headers["Retry-After"] = 503, "5"
            return page
        if not admitted:
            refuse_unchecked()
            return render(
                request, "platform/login.html", {"error": "Invalid email or password"}
            )
    try:
        admin = check_password(db, email=email, password=password)
    except UnauthorizedError:
        # Re-render at 200 with one generic message — never "no such admin"
        # versus "wrong password", which would turn this form into an account
        # enumeration oracle for the deployment's operators.
        return _login_page(request, "Invalid email or password")
    account_attempt_succeeded(request, account)
    kind = (
        Ticket.CODE if platform_second_factor.enrolled(db, admin.id) else Ticket.ENROL
    )
    pending = platform_second_factor.issue_ticket(db, admin.id, kind)
    response = _step_page(request, db, pending)
    assert response is not None
    _set_pending(response, request, pending)
    stamp = browser_stamp(db, email=email)
    if stamp is not None:
        known_browser.remember(
            response,
            request,
            scope="platform",
            account=account,
            stamp=stamp,
            secure=is_secure_request(request),
        )
    return response


@router.post("/logout", response_model=None, name="logout")
def logout(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> Response:
    """POST, never GET — a GET logout is a CSRF-exempt safe method any
    third-party page could trigger with an `<img src=...>`, which is the exact
    bug the tenant portal's `POST /admin/logout` fixed (F7)."""
    destination = surface_path(request, "login_form")
    session = _session_policy(request)
    revoke_platform_session(db, token=request.cookies.get(session.cookie_name))
    response = RedirectResponse(url=destination, status_code=302)
    response.delete_cookie(session.cookie_name, path=session.cookie_path)
    response.headers["HX-Redirect"] = destination
    return response


# ── Module inventory ────────────────────────────────────────────────────────


@router.get("", name="inventory")
def inventory(
    request: Request,
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    db: Session = Depends(get_platform_db),
) -> HTMLResponse:
    """What is installed, in the order it mounts, and which of the optional
    modules this installation runs. Only installed, migrated code can be chosen
    (ADR-0003); a change applies at the next start and no data is removed.
    """
    context = _inventory_context(request, db)
    return render(request, "platform/inventory.html", context)


def _installed(request: Request) -> tuple[Any, ...]:
    registry = getattr(request.app.state, "module_registry", None)
    return tuple(registry.startup_order()) if registry is not None else ()


def _choosable(request: Request) -> tuple[tuple[Any, ...], frozenset[str]]:
    # A link is no module of its own: it is not listed and not chosen.
    modules = tuple(m for m in _installed(request) if not m.joins)
    spec = getattr(request.app.state, "assembly_spec", None)
    if not getattr(spec, "module_choice", False):
        return modules, frozenset()
    return modules, frozenset(m.code for m in modules if not m.stays_on)


def _inventory_context(request: Request, db: Session) -> dict[str, object]:
    modules, choosable = _choosable(request)
    off = module_choice.names(resolve(db, module_choice.MODULES_OFF, tenant_id=None))
    # What this program started with, beside what is saved now.
    started = module_choice.applied_off()
    state, number = module_choice.running()
    records = module_absence.load(
        resolve(db, module_choice.MODULES_ABSENCE, tenant_id=None)
    )
    own = _own_types(request)
    installed = _installed(request)
    return {
        "returned": [
            _returned(request.app, installed, code, records, off, own)
            for code in module_absence.asked(records, off)
        ],
        "waiting": _waiting(module_absence.only_theirs(installed, off, own)),
        "retention_days": resolve(
            db, given_up.COMPLETION_RETENTION_DAYS, tenant_id=None
        ),
        "unheard_days": resolve(db, given_up.UNHEARD_WAIT_DAYS, tenant_id=None),
        # only what is off here too: what still runs is being delivered
        "closable": _closable(installed, off & started, own),
        "until": datetime.now(UTC).isoformat(),
        "given_up": given_up.platform_found(db),
        "given_up_total": given_up.platform_count(db),
        "choice_state": state,
        "choice_number": number,
        # in recovery nothing is running or off: the page says so instead
        "still_on": [] if state == "recovery" else sorted((off & choosable) - started),
        "still_off": [] if state == "recovery" else sorted((started & choosable) - off),
        "modules": modules,
        "choosable": choosable,
        "off": off,
        "needed": module_choice.needed_by(modules, off),
        "closing": module_choice.still_owed(modules, off & choosable),
        "stops": resolve(db, module_choice.LICENCE_STOPS, tenant_id=None),
        "active_nav": "inventory",
        "page_title": "Modules",
    }


def _own_types(request: Request) -> frozenset[str]:
    """The event types the application handles itself."""
    spec = getattr(request.app.state, "assembly_spec", None)
    registry = (getattr(spec, "providers", None) or {}).get(EVENT_HANDLERS_PROVIDER_KEY)
    return frozenset(registry.event_types) if registry is not None else frozenset()


def _waiting(types: frozenset[str]) -> str:
    """How many events wait for a module that is off."""
    if not types:
        return ""
    try:
        number = module_absence.count(types)
    except Exception:
        return "not counted"
    return str(number) if number else ""


def _closable(
    installed: tuple[Any, ...], off: frozenset[str], own: frozenset[str]
) -> list[dict[str, object]]:
    """Per event type that only switched-off modules hear: how many wait, and
    for which modules. For one that stays off for good."""
    found: list[dict[str, object]] = []
    for event_type in sorted(module_absence.only_theirs(installed, off, own)):
        try:
            number = module_absence.count({event_type}, undecided=True)
        except Exception:  # not counted: not offered
            continue
        if number:
            modules = [
                m.code for m in installed if event_type in module_absence.types_of([m])
            ]
            found.append(
                {"event_type": event_type, "number": number, "modules": modules}
            )
    return found


_NOT_DECIDED = {
    given_up.GONE: "It no longer waits. Read the page again.",
    given_up.UNKNOWN_OUTCOME: "It may already have been done.",
    given_up.OWN_RECORD: "Start it again where it belongs.",
}


@router.post("/modules/close-waiting", response_model=None, name="close_waiting")
def close_waiting(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    """A module that stays off for good: the events waiting for it are closed,
    with a reason. Only up to what the page showed, and only of types nothing
    that runs hears."""
    installed = _installed(request)
    _one_at_a_time(db)
    off = module_choice.names(resolve(db, module_choice.MODULES_OFF, tenant_id=None))
    theirs = module_absence.only_theirs(
        installed, off & module_choice.applied_off(), _own_types(request)
    )
    chosen = sorted(set(str(v) for v in request_form.getlist("type")))
    reason = str(request_form.get("why", "")).strip()[:200]
    until = str(request_form.get("until", ""))
    if not chosen or not set(chosen) <= theirs:
        raise HTTPException(status_code=409, detail="Choose again: modules changed.")
    if not reason:
        raise HTTPException(status_code=422, detail="Say why they are closed.")
    try:
        datetime.fromisoformat(until)
    except ValueError:
        raise HTTPException(status_code=409, detail="Read the page again.") from None
    closed = {
        event_type: module_absence.decide_all(event_type, "", until, reason)
        for event_type in chosen
    }
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.modules.waiting_closed",
        entity_type="installation",
        entity_id="modules",
        details={"events_closed": closed, "reason": reason, "until": until},
    )
    return Response(
        status_code=303, headers={"Location": surface_path(request, "inventory")}
    )


@router.post("/modules/given-up", response_model=None, name="decide_given_up")
def decide_given_up(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    """One of the platform's events that was given up: try it again or leave it."""
    reason = str(request_form.get("why", "")).strip()[:200]
    choice = str(request_form.get("choice", ""))
    try:
        event_id = UUID(str(request_form.get("event", "")))
    except ValueError:
        raise HTTPException(status_code=404) from None
    if choice not in ("again", "leave") or not reason:
        raise HTTPException(status_code=422, detail="Choose, and say why.")
    try:
        event_type = given_up.platform_decide(
            db, event_id, again=choice == "again", reason=reason
        )
    except given_up.Refused as exc:
        raise HTTPException(status_code=409, detail=_NOT_DECIDED[exc.why]) from exc
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.events.decided",
        entity_type="platform_outbox_event",
        entity_id=str(event_id),
        details={"event_type": event_type, "choice": choice, "reason": reason},
    )
    return Response(
        status_code=303, headers={"Location": surface_path(request, "inventory")}
    )


@router.post("/modules/retention", response_model=None, name="set_retention")
def set_retention(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    """How long the record of which listeners finished an event is kept, and how
    long an event nobody listens to waits. Both are read before either is kept."""
    typed = [(given_up.COMPLETION_RETENTION_DAYS, str(request_form.get("days", "")))]
    if "unheard_days" in request_form:
        typed.append(
            (given_up.UNHEARD_WAIT_DAYS, str(request_form.get("unheard_days")))
        )
    asked = []
    for spec, said in typed:
        try:
            days = int(said)
        except ValueError:
            days = 0
        if not (spec.min_value or 1) <= days <= (spec.max_value or days):
            raise HTTPException(status_code=422, detail="Give a number of days.")
        asked.append((spec, days))
    for spec, days in asked:
        if days == resolve(db, spec, tenant_id=None):
            continue
        upsert_by_key(db, spec.domain, spec.key, str(days), tenant_id=None)
        write_platform_audit_event(
            db,
            actor_admin_id=admin.id,
            action="kernel.events.retention_set",
            entity_type="setting",
            entity_id=f"{spec.domain}.{spec.key}",
            details={"days": days},
        )
    return Response(
        status_code=303, headers={"Location": surface_path(request, "inventory")}
    )


def _save(db: Session, setting: Any, value: str) -> None:
    upsert_by_key(db, module_choice.DOMAIN, setting.key, value, tenant_id=None)


def _next_number(db: Session) -> None:
    number = int(resolve(db, module_choice.MODULES_NUMBER, tenant_id=None)) + 1
    _save(db, module_choice.MODULES_NUMBER, str(number))


def _one_at_a_time(db: Session) -> None:
    """One save at a time: two would take the same number."""
    # the row is not there before the first save: the start stores no default
    if db.get_bind().dialect.name == "postgresql":
        lock = func.hashtextextended("dotmac.module_choice", 0)
        db.execute(select(func.pg_advisory_xact_lock(lock)))
    db.execute(
        select(DomainSetting.id)
        .where(
            DomainSetting.tenant_id.is_(None),
            DomainSetting.domain == str(module_choice.DOMAIN),
            DomainSetting.key == module_choice.MODULES_OFF.key,
        )
        .with_for_update()
    )


def _returned(
    app: Any,
    installed: tuple[Any, ...],
    code: str,
    records: module_absence.Records,
    off: frozenset[str],
    own: frozenset[str],
) -> dict[str, object]:
    """What the page shows of one returned module before the answer."""
    try:
        types = module_absence.waiting(installed, code, records, off, own)
        since = records[code].get("off_since", "")
        back = records[code].get("back", "")
        rows = {
            item.event_type: module_absence.first(item.event_type, since, back)
            for item in types
            if item.how == "unsaid" and item.number
        }
    except Exception as exc:
        _LOG.warning("waiting events not counted: %s", type(exc).__name__)
        return {"code": code, "types": None}
    jobs = {
        name: module_absence.job_state(
            app, name.partition(":")[0], name.partition(":")[2], run
        )
        for name, run in records[code].get("jobs", {}).items()
    }
    return {
        "code": code,
        "types": types,
        "rows": rows,
        "seen": _seen(types),
        "jobs": jobs,
        # what this press closes: a job's events only once it has finished
        "closing": sum(
            t.number
            for t in types
            if t.how == "nothing"
            or (
                t.how == "job"
                and all(jobs.get(f"{m}:{j}") == "finished" for m, j in t.jobs)
            )
        ),
        "going_on": sum(t.number for t in types if t.how == "shared"),
    }


def _seen(types: list[module_absence.Waiting]) -> str:
    return ";".join(f"{t.event_type}={t.how}:{t.number}" for t in types)


@router.post("/modules/answer", response_model=None, name="answer_module")
def answer_module(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    """The administrator has read what a returned module missed. Closes what is
    settled and lets it go; what is not stays held for a later answer."""
    _, choosable = _choosable(request)
    installed = _installed(request)
    code = str(request_form.get("code", ""))
    _one_at_a_time(db)
    off = module_choice.names(resolve(db, module_choice.MODULES_OFF, tenant_id=None))
    records = module_absence.load(
        resolve(db, module_choice.MODULES_ABSENCE, tenant_id=None)
    )
    if code not in choosable or code not in module_absence.asked(records, off):
        raise HTTPException(status_code=404)
    record = records[code]
    own = _own_types(request)
    try:
        types = module_absence.waiting(installed, code, records, off, own)
    except Exception as exc:
        raise HTTPException(
            status_code=409, detail="The waiting events could not be counted."
        ) from exc
    if str(request_form.get("seen", "")) != _seen(types):
        raise HTTPException(
            status_code=409, detail="What waits has changed. Read it again."
        )
    since, back = record.get("off_since", ""), record.get("back", "")
    everything = _whole_types(request_form, types)
    deliver, shut = _choices(request_form, types, since, back, set(everything))
    started = record.setdefault("jobs", {})
    for item in types:
        for module, job in item.jobs:
            run = started.get(f"{module}:{job}")
            if (
                run is not None
                and module_absence.job_state(request.app, module, job, run) != "failed"
            ):
                continue
            try:
                started[f"{module}:{job}"] = module_absence.start_job(
                    request.app, module, job
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=409, detail=f"The job {job} could not be started."
                ) from exc
    settled, closed = set(record.get("settled", ())), {}
    for item in types:
        if item.how == "off":
            continue
        if item.how == "job" and any(
            module_absence.job_state(
                request.app, module, job, started[f"{module}:{job}"]
            )
            != "finished"
            for module, job in item.jobs
        ):
            continue
        if item.how in ("nothing", "job"):
            closed[item.event_type] = module_absence.close(
                {item.event_type}, since, back
            )
        if item.how != "unsaid":
            settled.add(item.event_type)
    if deliver:
        module_absence.decide(deliver, None)
    for reason, rows in shut.items():
        module_absence.decide(rows, reason)
    for event_type, why in everything.items():
        module_absence.decide_all(event_type, since, back, why)
    for item in types:
        if item.how == "unsaid" and not module_absence.count(
            {item.event_type}, since, back, undecided=True
        ):
            settled.add(item.event_type)
    # Also a job of a type that went on at once: not done before it has ended well.
    caught_up = all(
        module_absence.job_state(
            request.app, name.partition(":")[0], name.partition(":")[2], run
        )
        == "finished"
        for name, run in started.items()
    )
    let_go = settled != set(record.get("settled", ()))
    record["settled"] = sorted(settled)
    if caught_up and {t.event_type for t in types} <= settled:
        record.update(answered_by=str(admin.id), done=datetime.now(UTC).isoformat())
    _save(db, module_choice.MODULES_ABSENCE, module_absence.dump(records))
    if let_go:  # every process starts again and lets those events go
        _next_number(db)
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.modules.answered",
        entity_type="installation",
        entity_id="modules",
        details={
            "module": code,
            "events_closed": closed,
            "rows_delivered": deliver,
            "rows_closed": shut,
            "types_decided": everything,
            "jobs": sorted(started),
            "let_go": sorted(settled),
        },
    )
    return Response(
        status_code=303, headers={"Location": surface_path(request, "inventory")}
    )


def _whole_types(
    form: FormData, types: list[module_absence.Waiting]
) -> dict[str, str | None]:
    """The types the person decided as a whole: ``None`` delivers, else why
    they are closed."""
    found: dict[str, str | None] = {}
    for item in types:
        if item.how != "unsaid":
            continue
        wanted = str(form.get(f"all_{item.event_type}", ""))
        if wanted == "deliver":
            found[item.event_type] = None
        elif wanted == "close":
            reason = str(form.get(f"why_all_{item.event_type}", "")).strip()
            if not reason:
                raise HTTPException(status_code=422, detail="Say why they are closed.")
            found[item.event_type] = reason[:200]
    return found


def _choices(
    form: FormData,
    types: list[module_absence.Waiting],
    since: str,
    back: str,
    whole: set[str],
) -> tuple[list[str], dict[str, list[str]]]:
    """The person's choice per shown record: rows to deliver, and rows to close
    by reason. Only rows that were shown; closing needs a reason."""
    shown = {
        row
        for item in types
        if item.how == "unsaid" and item.number and item.event_type not in whole
        for row, _, _ in module_absence.first(item.event_type, since, back)
    }
    deliver: list[str] = []
    shut: dict[str, list[str]] = {}
    for row in sorted(shown):
        wanted = str(form.get(f"act_{row}", ""))
        if wanted == "deliver":
            deliver.append(row)
        elif wanted == "close":
            reason = str(form.get(f"why_{row}", "")).strip()
            if not reason:
                raise HTTPException(status_code=422, detail="Say why it is closed.")
            shut.setdefault(reason[:200], []).append(row)
    return deliver, shut


@router.post("/modules", response_model=None, name="choose_modules")
def choose_modules(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    modules, choosable = _choosable(request)
    if not choosable:
        raise HTTPException(status_code=404)
    stops = str(request_form.get("stops", ""))
    if stops not in module_choice.STOPS:
        raise HTTPException(status_code=422)
    off = choosable - {str(v) for v in request_form.getlist("on")}
    needed = module_choice.needed_by(modules, off)
    if blocked := sorted(off & set(needed)):
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                f"{code} is needed by {', '.join(needed[code])}" for code in blocked
            ),
        )
    if stops == "switching_on":
        before = module_choice.names(
            resolve(db, module_choice.MODULES_OFF, tenant_id=None)
        )
        for found in modules:
            # a licence stops new use only: a module with records in it is
            # switched on, so they can be read, exported and closed off
            if (
                found.code in before - off
                and module_choice.missing_from_licence(db, found)
                and module_choice.holds_nothing(found)
            ):
                raise HTTPException(
                    status_code=422,
                    detail=f"The licence does not include {found.code}.",
                )
    registry = getattr(request.app.state, "module_registry", None)
    if registry is not None and (unmet := registry.contributions.unmet(off)):
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                f"{owner} does not run without a module that gives {point}"
                for owner, point in unmet
            ),
        )
    _one_at_a_time(db)
    saved = module_choice.names(resolve(db, module_choice.MODULES_OFF, tenant_id=None))
    going = off - saved
    coming = saved - off
    if standing := module_choice.holds_open(modules, going):
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                f"{code} cannot be switched off yet: " + ", ".join(held)
                for code, held in sorted(standing.items())
            ),
        )
    if holding := module_choice.holds_money(modules, going):
        users = module_choice.needed_by(modules, ())
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                f"{code} holds money records and cannot be switched off: "
                + ", ".join(held)
                + (f" (needed by {', '.join(users[code])})" if code in users else "")
                for code, held in sorted(holding.items())
            ),
        )
    arrives = connections.switching_on(_installed(request), coming, off)
    seen = ",".join(sorted(going))
    if arrives:
        seen += "+" + ",".join(sorted(coming))
    if (going or arrives) and str(request_form.get("seen", "")) != seen:
        parted = (
            {}
            if registry is None
            else connections.switching_off(
                registry.contributions, _installed(request), going, off
            )
        )
        return render(
            request,
            "platform/inventory.html",
            {
                **_inventory_context(request, db),
                "off": off,
                "stops": stops,
                "needed": needed,
                "seen": seen,
                "leaves": [
                    (code, [*parted.get(code, ()), *lines])
                    for code, lines in module_choice.preview(modules, going, off)
                ],
                "arrives": arrives,
            },
        )
    for setting, value in (
        (module_choice.MODULES_OFF, ",".join(sorted(off))),
        (module_choice.LICENCE_STOPS, stops),
    ):
        upsert_by_key(db, module_choice.DOMAIN, setting.key, value, tenant_id=None)
    if off != saved:
        records = module_absence.load(
            resolve(db, module_choice.MODULES_ABSENCE, tenant_id=None)
        )
        records = module_absence.changed(
            records, off - saved, saved - off, datetime.now(UTC)
        )
        for manifest in modules:
            if manifest.code in off - saved and module_choice.holds_nothing(manifest):
                records[manifest.code]["empty"] = True
        _save(db, module_choice.MODULES_ABSENCE, module_absence.dump(records))
        _next_number(db)
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.modules.chosen",
        entity_type="installation",
        entity_id="modules",
        details={"off": sorted(off), "licence_stops": stops},
    )
    if going or coming:
        db.commit()  # the choice is saved before anything follows from it
    if going:
        module_choice.end_at_switching_off(
            frozenset(
                str(found.db_schema)
                for found in modules
                if found.code in going and getattr(found, "db_schema", None)
            ),
            at=datetime.now(UTC),
            by=str(admin.id),
        )
    if coming:
        module_choice.end_at_switching_on(
            frozenset(coming), at=datetime.now(UTC), by=str(admin.id)
        )
    return Response(
        status_code=303, headers={"Location": surface_path(request, "inventory")}
    )


# ── Monitoring ──────────────────────────────────────────────────────────────


@router.get("/monitoring", name="monitoring")
def monitoring(
    request: Request,
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> HTMLResponse:
    """The monitoring values in force. Deployment-wide, so the operator's screen;
    read-only, because they are read from the environment at start."""
    current = getattr(request.app.state, "monitoring_settings", None)
    return render(
        request,
        "platform/monitoring.html",
        {
            "values": monitoring_values(current) if current is not None else (),
            "checks": monitoring_checks(request.app, current),
            "active_nav": "monitoring",
        },
    )


# ── Health ──────────────────────────────────────────────────────────────────


@router.get("/app-health", name="app_health")
def app_health(
    request: Request,
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> HTMLResponse:
    """The declared health lines about the whole installation."""
    return render(
        request,
        "platform/app_health.html",
        {
            "sections": read_deployment_sections(request.app),
            "active_nav": "app_health",
            "page_title": "Health",
        },
    )


@router.post("/app-health", response_model=None, name="app_health_mark")
def app_health_mark(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    code = str(request_form.get("section", ""))[:120]
    ref = str(request_form.get("ref", ""))[:200]
    found = next(
        (
            section
            for _, section in health_sections(request.app)
            if section.code == code and section.scope == DEPLOYMENT
        ),
        None,
    )
    if found is None or found.action is None or not declared_tenancy():
        raise HTTPException(status_code=404)
    try:
        subject = found.action.run(
            HealthContext(request.app, db, None), ref, str(admin.id)
        )
    except LookupError as error:
        raise HTTPException(status_code=404) from error
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.health.marked",
        entity_type="health_line",
        entity_id=ref,
        details={"section": found.code, "subject": subject},
    )
    destination = surface_path(request, "app_health")
    return Response(status_code=204, headers={"HX-Redirect": destination})


@router.post("/address", response_model=None, name="set_app_address")
def set_app_address(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> Response:
    """The installation's own address, typed when it is installed."""
    address = checked_address(str(request_form.get("address", "")))
    if not address:
        raise HTTPException(
            status_code=422, detail="Write it in full, as https://name.of.yours"
        )
    upsert_by_key(db, APP_ADDRESS.domain, APP_ADDRESS.key, address, tenant_id=None)
    write_platform_audit_event(
        db,
        actor_admin_id=admin.id,
        action="kernel.address.set",
        entity_type="installation",
        entity_id="app_address",
        details={"address": address},
    )
    destination = surface_path(request, "app_health")
    return Response(status_code=204, headers={"HX-Redirect": destination})


# ── Feature flags ───────────────────────────────────────────────────────────


@router.get("/flags", name="flags")
def flags_index(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> HTMLResponse:
    return render(request, "platform/flags.html", _flags_context(db))


def _flags_context(db: Session) -> dict[str, object]:
    """Declared flags joined to their DEPLOYMENT-scope override, if any.

    Deployment scope only: a platform operator sets the fleet-wide value here.
    Per-tenant overrides are a tenant-scoped decision and would need a tenant
    picker plus its own audit trail — deliberately not conflated into this
    screen.
    """
    overrides = {
        row.flag_code: row
        for row in db.execute(
            select(FeatureFlagOverride).where(FeatureFlagOverride.tenant_id.is_(None))
        ).scalars()
    }
    return {
        "flags": [
            {"spec": spec, "override": overrides.get(spec.code)}
            for spec in active_flags().specs()
        ],
        "active_nav": "flags",
        "page_title": "Feature flags",
    }


@router.post("/flags/{code}", response_model=None, name="set_flag")
def set_flag(
    request: Request,
    code: str,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse:
    """Set or clear this flag's deployment-scope override.

    `active_flags().require(code)` first: an override may only reference a
    DECLARED flag, the same rule that holds for entitlement grants and
    capability codes. Without it the table would accumulate rows for flags that
    no longer exist, and nothing would ever notice.
    """
    form = request_form
    action = str(form.get("action", ""))
    value = str(form.get("value", ""))
    rollout = str(form.get("rollout", ""))
    active_flags().require(code)
    row = db.execute(
        select(FeatureFlagOverride).where(
            FeatureFlagOverride.tenant_id.is_(None),
            FeatureFlagOverride.flag_code == code,
        )
    ).scalar_one_or_none()

    if action == "clear":
        if row is not None:
            db.delete(row)
    else:
        if row is None:
            row = FeatureFlagOverride(tenant_id=None, flag_code=code)
            db.add(row)
        row.kill_switch = action == "kill"
        row.value = None if action in {"kill", "rollout"} else (value == "on")
        row.rollout_percentage = (
            int(rollout) if action == "rollout" and rollout else None
        )
        row.updated_by = admin.id
    db.flush()
    return render(request, "platform/_flags_table.html", _flags_context(db))


# ── Tenant entitlements ─────────────────────────────────────────────────────
#
# WHY THESE SCREENS ARE PER-TENANT, and not one fleet-wide matrix.
#
# `tenant_entitlement_grants` carries a single RLS policy,
# `tenant_id = app_current_tenant_id()`. `platform_api` never sets
# `app.current_tenant`, so that function returns NULL for it and `NULL = NULL`
# is not true in SQL — the role can read and write NOTHING in that table
# despite holding the GRANT. (Contrast `feature_flag_overrides` and
# `domain_settings`, whose migrations give `platform_api` a dedicated policy for
# their deployment-scope rows; there is no equivalent here because every grant
# row belongs to a tenant.)
#
# The established idiom for this exact situation is `provision_tenant`: run on
# the platform session and set the tenant context for the transaction. That
# makes the screens naturally per-tenant — pick a tenant, then see and edit its
# grants — which is also the only shape that scales past a handful of tenants.
# A fleet-wide matrix would need one context switch per tenant per page load.


def _set_tenant_context(db: Session, tenant_id: UUID) -> None:
    """Establish RLS tenant context on THIS transaction.

    Same `set_config(..., is_local := true)` idiom as
    `app.features.tenants.service.provision_tenant`, and for the same reason:
    `platform_api` has no BYPASSRLS, and the grant table is FORCE-RLS.
    """
    db.execute(
        select(func.set_config("app.current_tenant", str(tenant_id), True))
    ).scalar_one()


@router.get("/entitlements", name="entitlements")
def entitlements_index(
    request: Request,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> HTMLResponse:
    """The tenant picker. `tenants` is a platform-level table with no
    tenant_id of its own, so listing it needs no context."""
    tenants = list(db.execute(select(Tenant).order_by(Tenant.slug)).scalars())
    return render(
        request,
        "platform/entitlements.html",
        {
            "tenants": tenants,
            "active_nav": "entitlements",
            "page_title": "Entitlements",
        },
    )


def _tenant_grants_context(db: Session, tenant: Tenant) -> dict[str, object]:
    _set_tenant_context(db, tenant.id)
    granted = {
        row.capability_code: row.granted
        for row in db.execute(
            select(TenantEntitlementGrant).where(
                TenantEntitlementGrant.tenant_id == tenant.id
            )
        ).scalars()
    }
    return {
        "tenant": tenant,
        "capabilities": sorted(active_capabilities().codes()),
        "granted": granted,
        "active_nav": "entitlements",
        "page_title": f"Entitlements — {tenant.slug}",
    }


@router.get("/entitlements/{tenant_id}", name="tenant_entitlements")
def tenant_entitlements(
    request: Request,
    tenant_id: UUID,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
) -> HTMLResponse:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFoundError("Tenant not found")
    return render(
        request, "platform/tenant_entitlements.html", _tenant_grants_context(db, tenant)
    )


@router.post(
    "/entitlements/{tenant_id}/{code}",
    response_model=None,
    name="set_entitlement",
)
def set_entitlement(
    request: Request,
    tenant_id: UUID,
    code: str,
    db: Session = Depends(get_platform_db),
    admin: PlatformAdmin = Depends(require_platform_web_auth),
    request_form: FormData = Depends(_read_form),
) -> HTMLResponse:
    """Grant or revoke one capability for one tenant.

    Revoking sets `granted=False` rather than deleting the row — `revoked` and
    `not_granted` are different answers, and an operator needs to tell "we took
    it away" from "they never had it" months later. `source` records who did it.
    """
    granted = str((request_form).get("granted", ""))
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFoundError("Tenant not found")
    _set_tenant_context(db, tenant_id)
    grant_entitlement(
        db,
        tenant_id=tenant_id,
        capability_code=code,
        catalogue=active_capabilities(),
        granted=granted == "on",
        source=f"platform-admin:{admin.email}",
    )
    db.flush()
    return render(
        request,
        "platform/_tenant_entitlements_table.html",
        _tenant_grants_context(db, tenant),
    )


PLATFORM_WEB_SURFACE = WebSurfaceContribution(
    code="control_plane",
    facet="platform_admin",
    routers=(router,),
    pages=(
        WebPage("monitoring", LocalizedText("platform.monitoring", "Monitoring")),
        WebPage("app_health", LocalizedText("platform.app_health", "Health")),
    ),
    navigation=(
        WebNavItem(
            code="platform.monitoring",
            region="primary",
            label=None,
            route_name="monitoring",
            order=40,
        ),
        WebNavItem(
            code="platform.health",
            region="primary",
            label=None,
            route_name="app_health",
            order=45,
        ),
        WebNavItem(
            code="platform.modules",
            region="primary",
            label=LocalizedText("platform.modules", "Modules"),
            route_name="inventory",
            order=10,
        ),
        WebNavItem(
            code="platform.flags",
            region="primary",
            label=LocalizedText("platform.flags", "Feature flags"),
            route_name="flags",
            order=20,
        ),
        WebNavItem(
            code="platform.entitlements",
            region="primary",
            label=LocalizedText("platform.entitlements", "Entitlements"),
            route_name="entitlements",
            order=30,
        ),
    ),
    supported_ui_contract_versions=frozenset({1}),
)


__all__ = [
    "PLATFORM_COOKIE",
    "PLATFORM_COOKIE_AUTHENTICATION",
    "PLATFORM_WEB_SURFACE",
    "require_platform_web_auth",
    "router",
]
