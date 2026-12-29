"""Platform-admin authentication — the ONE platform guard + its auth routes.

Platform actors get their own identity (`dotmac_kernel.models_platform`) and
their own guard (`require_platform_admin`), deliberately separate from the
tenant `Party`/`AuthSession` model — see that module's docstring and
ADR-0004.

DECISION (Task 1): the platform auth endpoints live HERE, in core, with a
router mounted directly in `app/main.py` — NOT as a feature manifest. The
manifest/capability model exists for TENANT capabilities (per-tenant
enablement, admin-portal surfaces); the platform control plane must exist
even with every feature disabled (`DISABLED_FEATURES=*`, `WEB_ENABLED=false`)
or there would be no way to operate the deployment at all.

Token model — one signer, two token populations that can never cross:
- Tenant tokens (`dotmac_kernel.security.issue_access_token`): `sub` = party id,
  `tenant_id` claim, NO `aud` claim.
- Platform tokens (`issue_platform_token` below): `sub` = platform-admin id,
  `aud="platform"`, no tenant claim.
`require_platform_admin` rejects any token whose `aud` is not exactly
`"platform"`, and `dotmac_kernel.deps.authenticate_request` requires a matching
`tenant_id` claim platform tokens don't carry — so each surface structurally
rejects the other population's tokens.

Host model: platform routes resolve ONLY on `settings.platform_root_domain`.
The middleware already refuses to treat `/platform/*` on any other host as
platform-valid (`dotmac_kernel.middleware.tenant._is_platform_path`, host-exact);
the guard re-checks the host itself as defense-in-depth so a middleware
regression alone cannot re-expose the surface.

OIDC: deliberately NOT the default platform identity — a starter cannot
assume an IdP exists. `require_platform_admin` is the single seam a project
replaces to plug in OIDC (swap token validation; keep the host check and the
active-admin check). Documented in ADR-0004.

Bootstrap: `scripts/create_platform_admin.py` (CLI, platform/migration DB
credentials — the same trust boundary as running migrations). There is no
HTTP self-registration path for platform admins, ever.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from dotmac_kernel import known_browser, platform_second_factor, sessions
from dotmac_kernel.config import settings
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.exceptions import UnauthorizedError
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    account_attempt_succeeded,
    account_attempt_wait,
    account_wide_over_limit,
)
from dotmac_kernel.models_platform import PlatformAdmin, PlatformSession
from dotmac_kernel.request_evidence import (
    UNSET_EVIDENCE,
    RequestActor,
    bind_actor,
    current_evidence,
)
from dotmac_kernel.security import (
    decode_access_token,
    encode_jwt,
    hash_password,
    hash_token,
    verify_password,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_deps import WebAuthRedirect, request_target
from dotmac_kernel.web_surfaces import (
    BrowserCredentialTransport,
    BrowserSessionPolicy,
    WebSurfaceError,
    current_session_policy,
)

PLATFORM_AUDIENCE = "platform"
PLATFORM_COOKIE = "platform_access_token"  # nosec B105 -- a name
PLATFORM_LOGIN_PATH = "/platform/login"

# Constant-work login: verified against when the email doesn't resolve to an
# active admin, so the "no such admin" and "wrong password" paths both run
# exactly one password verification.
#: `sessions.longest` for the control plane: no company, the platform's setting.
_NO_COMPANY = None

_DUMMY_HASH = hash_password("platform-dummy-password-for-constant-work")


def _request_host(request: Request) -> str:
    return (request.headers.get("host") or "").split(":")[0].lower()


def _platform_root() -> str:
    return settings.platform_root_domain.lower().lstrip(".")


def require_platform_host(request: Request) -> None:
    """Pre-auth platform-surface guard: the platform surface only EXISTS on
    the platform root host — anywhere else it 404s (mirroring the
    middleware's decision for unresolved paths). This is the guard for the
    genuinely pre-auth platform routes (login); everything else uses
    `require_platform_admin`, which embeds the same check."""
    if _request_host(request) != _platform_root():
        raise HTTPException(status_code=404, detail="Not found")


def issue_platform_token(
    admin_id: UUID, *, expires_at: datetime | None = None, db: Session | None = None
) -> tuple[str, datetime]:
    """Signed platform-audience bearer token + its expiry."""
    if expires_at is None:
        life = (
            timedelta(seconds=settings.jwt_ttl_seconds)
            if db is None
            else sessions.longest(db, _NO_COMPANY)
        )
        expires_at = datetime.now(UTC) + life
    payload = {
        "sub": str(admin_id),
        "aud": PLATFORM_AUDIENCE,
        "exp": int(expires_at.timestamp()),
        "jti": secrets.token_urlsafe(16),
    }
    return encode_jwt(payload), expires_at


def _idle_end(db: Session, now: datetime, end: datetime) -> datetime:
    minutes = resolve(db, sessions.IDLE_MINUTES, tenant_id=None)
    return min(now + timedelta(minutes=minutes), end)


def _live(now: datetime) -> tuple:
    """A working session: its second step proved, not ended, not idle too long."""
    return (
        PlatformSession.revoked_at.is_(None),
        PlatformSession.expires_at > now,
        PlatformSession.second_step_at.is_not(None),
        or_(
            PlatformSession.idle_expires_at.is_(None),
            PlatformSession.idle_expires_at > now,
        ),
    )


def _end_reused(session_id: UUID) -> None:
    """In its own transaction: the refused request rolls its own one back."""
    from dotmac_kernel.session_runtime import resolve_database_runtime

    with resolve_database_runtime().platform_session() as db:
        db.execute(
            update(PlatformSession)
            .where(PlatformSession.id == session_id)
            .values(revoked_at=datetime.now(UTC))
        )


def _find(db: Session, token: str) -> PlatformSession | None:
    now = datetime.now(UTC)
    digest = hash_token(token)
    session = db.scalars(
        select(PlatformSession)
        .where(
            *_live(now),
            or_(
                PlatformSession.token_hash == digest,
                PlatformSession.previous_token_hash == digest,
            ),
        )
        .execution_options(populate_existing=True)
    ).first()
    if session is None or session.token_hash == digest:
        return session
    grace = timedelta(seconds=resolve(db, sessions.GRACE_SECONDS, tenant_id=None))
    rotated = session.token_rotated_at
    if rotated and sessions.aware(rotated) + grace > now:
        return session
    _end_reused(session.id)
    return None


def _touch(db: Session, session: PlatformSession) -> None:
    """Move the idle end, at most once a minute and never waiting for a lock."""
    now = datetime.now(UTC)
    seen = session.last_seen_at
    if seen is None or now - sessions.aware(seen) < timedelta(minutes=1):
        return
    free = (
        select(PlatformSession.id)
        .where(PlatformSession.id == session.id)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        update(PlatformSession)
        .where(PlatformSession.id.in_(free), PlatformSession.revoked_at.is_(None))
        .values(
            last_seen_at=now,
            idle_expires_at=_idle_end(db, now, sessions.aware(session.expires_at)),
        )
        .execution_options(synchronize_session=False)
    )


def renew(db: Session, *, token: str) -> tuple[str, datetime] | None:
    """A new token for the same session and the same fixed end."""
    now = datetime.now(UTC)
    session = db.scalars(
        select(PlatformSession)
        .where(*_live(now), PlatformSession.token_hash == hash_token(token))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if session is None:
        return None
    new, end = issue_platform_token(
        session.admin_id, expires_at=sessions.aware(session.expires_at)
    )
    session.previous_token_hash = session.token_hash
    session.token_hash = hash_token(new)
    session.token_rotated_at = now
    session.last_seen_at = now
    session.idle_expires_at = _idle_end(db, now, end)
    db.flush()
    return new, end


def authenticate_platform_request(
    request: Request, db: Session, *, token: str
) -> PlatformAdmin | None:
    """Pure predicate mirror of `dotmac_kernel.deps.authenticate_request` for the
    platform surface: returns the authenticated `PlatformAdmin` or `None` on
    ANY failure — host mismatch, bad signature/expiry, wrong/missing `aud`,
    no live `platform_sessions` row with its second step proved, or inactive
    admin. Never raises."""
    if _request_host(request) != _platform_root():
        return None

    payload = decode_access_token(token)
    if payload is None or payload.get("aud") != PLATFORM_AUDIENCE:
        return None

    try:
        admin_id = UUID(str(payload["sub"]))
    except (KeyError, ValueError):
        return None

    session = _find(db, token)
    if session is None or session.admin_id != admin_id:
        return None

    admin = db.get(PlatformAdmin, admin_id)
    if admin is None or not admin.is_active:
        return None
    _touch(db, session)
    return admin


async def require_platform_admin(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_platform_db),
) -> PlatformAdmin:
    """THE platform guard: host-exact (404 off the root host — the surface
    does not exist there), then bearer-token platform authentication (401)."""
    require_platform_host(request)
    token = _bearer_token(authorization)
    if token is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    # Authenticate off the event loop as before, then bind on the ASGI task:
    # writes inside a synchronous dependency's threadpool context do not flow
    # back to domain consumers or request observation.
    admin = await run_in_threadpool(
        authenticate_platform_request, request, db, token=token
    )
    if admin is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    _bind_platform_actor(admin)
    return admin


def _browser_session_policy(request: Request) -> BrowserSessionPolicy:
    try:
        return current_session_policy(request)
    except WebSurfaceError:
        return BrowserSessionPolicy(
            cookie_name=PLATFORM_COOKIE, cookie_path="/platform"
        )


async def require_platform_web_auth(
    request: Request,
    db: Session = Depends(get_platform_db),
) -> PlatformAdmin:
    """Authenticate the platform browser cookie and decide no authorization."""

    require_platform_host(request)
    token = request.cookies.get(_browser_session_policy(request).cookie_name)
    login_path = (
        None
        if getattr(request.app.state, "web_surface_registry", None) is not None
        else PLATFORM_LOGIN_PATH
    )
    if not token:
        raise WebAuthRedirect(next_url=request_target(request), login_path=login_path)
    # Authenticate off the event loop as before, then bind on the ASGI task:
    # writes inside a synchronous dependency's threadpool context do not flow
    # back to domain consumers or request observation.
    admin = await run_in_threadpool(
        authenticate_platform_request, request, db, token=token
    )
    if admin is None:
        raise WebAuthRedirect(next_url=request_target(request), login_path=login_path)
    _bind_platform_actor(admin)
    return admin


def _bind_platform_actor(admin: PlatformAdmin) -> None:
    if current_evidence() is not UNSET_EVIDENCE:
        # Platform credentials carry no authorization-scope claim. A human
        # platform admin is the audit vocabulary's user; membership is not a
        # scope and this record grants nothing.
        bind_actor(RequestActor(kind="user", id=str(admin.id), scopes=()))


class PlatformCookieAuthenticationProvider:
    """Typed authentication binding for an assembly's platform facet."""

    transport = BrowserCredentialTransport.COOKIE_SESSION

    @property
    def dependency(self):
        return require_platform_web_auth


PLATFORM_COOKIE_AUTHENTICATION = PlatformCookieAuthenticationProvider()


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token


# ---------------------------------------------------------------------------
# Service functions (the only DB-touching logic; route handlers below stay
# thin, same contract as feature router/service splits).
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StepNeeded:
    """The password was right; the second step is still owed."""

    admin_id: UUID
    enrolled: bool


def issue_session(db: Session, *, admin_id: UUID) -> tuple[str, datetime]:
    """A session for an operator whose second step is proved. Never call it
    otherwise."""
    now = datetime.now(UTC)
    token, expires_at = issue_platform_token(admin_id, db=db)
    db.add(
        PlatformSession(
            admin_id=admin_id,
            token_hash=hash_token(token),
            expires_at=expires_at,
            last_seen_at=now,
            idle_expires_at=_idle_end(db, now, expires_at),
            second_step_at=now,
        )
    )
    db.flush()
    return token, expires_at


def check_password(db: Session, *, email: str, password: str) -> PlatformAdmin:
    """Constant-work on the miss paths (see `_DUMMY_HASH`)."""
    normalized = email.strip().lower()
    admin = db.scalars(
        select(PlatformAdmin).where(func.lower(PlatformAdmin.email) == normalized)
    ).first()
    if admin is None or not admin.is_active:
        refuse_unchecked(password)
        raise UnauthorizedError("Invalid credentials")
    if not verify_password(password, admin.password_hash):
        raise UnauthorizedError("Invalid credentials")
    return admin


def login(
    db: Session, *, email: str, password: str, code: str | None = None
) -> tuple[str, datetime] | StepNeeded | None:
    """Sign a program in: a session, `StepNeeded`, or None for a refused code
    (the caller commits, so the try is counted). Never a session without the
    second step; a recovery code is for the browser."""
    admin = check_password(db, email=email, password=password)
    ready = platform_second_factor.enrolled(db, admin.id)
    if not ready or not code:
        return StepNeeded(admin.id, ready)
    if (
        platform_second_factor.check(db, admin.id, code, recovery=False).result
        != "totp"
    ):
        return None
    return issue_session(db, admin_id=admin.id)


def browser_stamp(db: Session, *, email: str) -> str | None:
    """What a known-browser cookie of this operator is bound to: the operator and
    their current password hash, never shown. A password change revokes the
    cookies. `None` for an unknown or inactive operator."""
    normalized = email.strip().lower()
    admin = db.scalars(
        select(PlatformAdmin).where(func.lower(PlatformAdmin.email) == normalized)
    ).first()
    if admin is None or not admin.is_active:
        return None
    return f"{admin.id}|{admin.password_hash}"


def refuse_unchecked(password: str = "x") -> None:  # noqa: S107
    """The one dummy verification a sign-in with no real credential costs: a miss
    in `login`, and a sign-in refused without being checked (the account-wide
    limit), so neither is cheaper than a wrong password."""
    verify_password(password, _DUMMY_HASH)


def _account_wait(request: Request, email: str) -> int:
    """Seconds to wait for this account from this address (the per-account limit);
    503 when the limiter cannot count."""
    try:
        return account_attempt_wait(request, email.strip().lower()[:320])
    except AccountAttemptUnavailable as error:
        raise HTTPException(
            status_code=503,
            detail="Rate limiting is unavailable",
            headers={"Retry-After": "5"},
        ) from error


def logout(db: Session, *, token: str | None) -> None:
    """Revoke the `PlatformSession` backing `token`, if any. No-ops on a
    missing/already-revoked token — logout always succeeds for the caller."""
    if not token:
        return
    session = db.scalars(
        select(PlatformSession)
        .where(PlatformSession.token_hash == hash_token(token))
        .where(PlatformSession.revoked_at.is_(None))
    ).first()
    if session is None:
        return
    session.revoked_at = datetime.now(UTC)
    db.flush()


# ---------------------------------------------------------------------------
# Routes — mounted directly in app/main.py (see module docstring DECISION).
# ---------------------------------------------------------------------------


class PlatformLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    #: The authenticator code.
    code: str | None = Field(default=None, max_length=16)


class PlatformTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


platform_auth_router = APIRouter(prefix="/platform/auth", tags=["platform"])


@platform_auth_router.post(
    "/login",
    response_model=PlatformTokenResponse,
    dependencies=[Depends(require_platform_host)],
)
def platform_login(
    payload: PlatformLoginRequest,
    request: Request,
    db: Session = Depends(get_platform_db),
) -> PlatformTokenResponse | JSONResponse:
    wait = _account_wait(request, payload.email)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(wait)},
        )
    account = payload.email.strip().lower()[:320]
    try:
        over = account_wide_over_limit(
            request, known_browser.account_name("platform", account)
        )
        if over and not known_browser.admitted_over_the_wide_limit(
            request,
            scope="platform",
            account=account,
            stamp=browser_stamp(db, email=payload.email),
        ):
            # A stranger over the account-wide budget: the ordinary refusal, with
            # the work of one, so the limit is not visible.
            refuse_unchecked(payload.password)
            raise UnauthorizedError("Invalid credentials")
    except AccountAttemptUnavailable as error:
        raise HTTPException(
            status_code=503,
            detail="Rate limiting is unavailable",
            headers={"Retry-After": "5"},
        ) from error
    result = login(
        db, email=payload.email, password=payload.password, code=payload.code
    )
    # Answered, not raised: a raised refusal rolls back the count of wrong codes.
    if result is None:
        return JSONResponse({"detail": "Invalid credentials"}, status_code=401)
    account_attempt_succeeded(request, account)
    if isinstance(result, StepNeeded):
        detail = (
            "second_step_required"
            if result.enrolled
            else "second_step_enrolment_required"
        )
        return JSONResponse({"detail": detail}, status_code=403)
    return PlatformTokenResponse(access_token=result[0])


@platform_auth_router.post("/renew", response_model=PlatformTokenResponse)
def platform_renew(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_platform_db),
    _admin: PlatformAdmin = Depends(require_platform_admin),
) -> PlatformTokenResponse:
    renewed = renew(db, token=_bearer_token(authorization) or "")
    if renewed is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return PlatformTokenResponse(access_token=renewed[0])


@platform_auth_router.post("/logout", status_code=204)
def platform_logout(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_platform_db),
    _admin: PlatformAdmin = Depends(require_platform_admin),
) -> Response:
    logout(db, token=_bearer_token(authorization))
    return Response(status_code=204)


__all__ = [
    "PLATFORM_AUDIENCE",
    "PLATFORM_COOKIE",
    "PLATFORM_COOKIE_AUTHENTICATION",
    "PLATFORM_LOGIN_PATH",
    "platform_auth_router",
    "require_platform_admin",
    "require_platform_web_auth",
]
