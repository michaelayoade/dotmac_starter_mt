"""The JSON API for programs: register, sign in (with the second step's code),
renew, the person's own sessions, and `GET /auth/me`.

A bearer token from `login` is backed by the same `AuthSession` a browser
sign-in issues. Self-registration is closed unless the tenant's
`auth.registration_policy` is `open`, and it grants no role.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel import push_addresses, second_factor, sessions
from dotmac_kernel.deps import get_db, require_tenant, require_user_auth
from dotmac_kernel.middleware.rate_limit import trusted_client_address
from dotmac_kernel.models import Party, Tenant
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from dotmac_staff_workspace.signin import accounts, service
from dotmac_staff_workspace.signin.limits import Verdict, count_attempt, passed
from dotmac_staff_workspace.signin.schemas import (
    CurrentUserResponse,
    LoginRequest,
    PushAddressRequest,
    RegisterRequest,
    SessionView,
    TokenResponse,
)

router = APIRouter(
    prefix="/auth", tags=["auth"], dependencies=[Depends(require_tenant)]
)


def _registration_open(
    db: Session = Depends(get_db), tenant: Tenant = Depends(require_tenant)
) -> None:
    accounts.require_open_registration(db, tenant)


# FastAPI runs a dependency before it judges the body.
@router.post(
    "/register",
    response_model=CurrentUserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_registration_open)],
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> CurrentUserResponse:
    return _current_user_response(accounts.register(db, tenant, payload))


@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> TokenResponse | JSONResponse:
    # The same count as the sign-in page's, for the same account.
    attempt = count_attempt(request, db, tenant, payload.email)
    if attempt.verdict is Verdict.UNAVAILABLE:
        raise HTTPException(
            status_code=503,
            detail="Rate limiting is unavailable",
            headers={"Retry-After": "5"},
        )
    if attempt.verdict is Verdict.WAIT:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(attempt.wait)},
        )
    if attempt.verdict is Verdict.REFUSE:
        service.refuse_api_unchecked()
    address = trusted_client_address(request) or None
    result = service.api_sign_in(
        db,
        tenant,
        payload.email,
        payload.password,
        code=payload.code,
        client_address=address,
        user_agent=request.headers.get("user-agent"),
    )
    if result is not None:
        passed(request, attempt)
    if isinstance(result, str):
        return TokenResponse(access_token=result)
    # Answered, not raised: a raised refusal rolls back the count of wrong codes.
    if result is None:
        return JSONResponse({"detail": "Invalid credentials"}, status_code=401)
    detail = (
        "second_step_required" if result.enrolled else "second_step_enrolment_required"
    )
    return JSONResponse({"detail": detail}, status_code=403)


# The sign-in that can carry out the second step: where this route is served,
# the step is demanded of every session (`second_factor.composed`).
setattr(login, second_factor.STEP_PAGES_ATTR, True)


def _token(authorization: str | None) -> str:
    """The bearer token `require_user_auth` has already accepted."""
    return (authorization or "").partition(" ")[2]


@router.post("/renew", response_model=TokenResponse)
def renew(
    authorization: str | None = Header(default=None),
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> TokenResponse:
    renewed = sessions.renew(db, tenant_id=tenant.id, token=_token(authorization))
    if renewed is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return TokenResponse(access_token=renewed[0])


@router.get("/sessions", response_model=list[SessionView])
def my_sessions(
    authorization: str | None = Header(default=None),
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> list[SessionView]:
    token = _token(authorization)
    return [
        SessionView(
            id=row.id,
            current=sessions.is_current(row, token),
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            ip=row.ip,
            user_agent=row.user_agent,
        )
        for row in sessions.own_sessions(db, tenant_id=tenant.id, party_id=party.id)
    ]


@router.delete("/sessions/{session_id}", status_code=204)
def end_my_session(
    session_id: UUID,
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    if not service.withdraw(db, tenant, party.id, session_id=session_id):
        # Somebody else's, unknown and already ended answer alike.
        raise HTTPException(status_code=404, detail="Not found")
    return Response(status_code=204)


@router.delete("/sessions", status_code=204)
def end_all_my_sessions(
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    service.withdraw(db, tenant, party.id)
    return Response(status_code=204)


@router.get("/me", response_model=CurrentUserResponse)
def me(
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
) -> CurrentUserResponse:
    return _current_user_response(accounts.current_user(db, party))


def _current_user_response(view: accounts.PersonView) -> CurrentUserResponse:
    return CurrentUserResponse(
        id=view.id,
        email=view.email,
        first_name=view.first_name,
        last_name=view.last_name,
        tenant_id=view.tenant_id,
    )


def _own_session(
    authorization: str | None, party: Party, db: Session, tenant: Tenant
) -> sessions.AuthSession:
    """The sign-in that asks: an address is registered and ended by it alone."""
    found = sessions.find(db, tenant_id=tenant.id, token=_token(authorization))
    if found is None or found.party_id != party.id:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return found


@router.put("/push", status_code=status.HTTP_204_NO_CONTENT)
def register_push(
    payload: PushAddressRequest,
    authorization: str | None = Header(default=None),
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    """This device agrees to push messages, under this sign-in."""
    own = _own_session(authorization, party, db, tenant)
    push_addresses.register(db, session=own, address=payload.address)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/push", status_code=status.HTTP_204_NO_CONTENT)
def end_push(
    authorization: str | None = Header(default=None),
    party: Party = Depends(require_user_auth),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    own = _own_session(authorization, party, db, tenant)
    push_addresses.forget(db, tenant_id=tenant.id, session_ids=[own.id])
    return Response(status_code=status.HTTP_204_NO_CONTENT)
