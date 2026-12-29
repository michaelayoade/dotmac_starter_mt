"""Signing in through an outside provider (OIDC), for staff and for portals.

The app says where the connections come from; each builds its relying party for
one request, or None while it is not connected. Which of them staff may use is
switched on per connection (staff_sign_in.py); portals may not yet. The
connection is made and kept on the integrator's connections page;
the kernel imports no provider package. The provider proves who the person is;
who that is here comes from an explicit external identity binding, and nobody is
made or matched by e-mail address.

Password sign-in never depends on any of this: offering a provider reads the
database only, and a provider that is down refuses its own road alone.

The sign-in page's own address is the redirect address, so no other route is
open before authentication.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from dotmac_kernel.config import settings
from dotmac_kernel.external_identity import (
    ResolvedExternalIdentity,
    finalize_external_login,
)
from dotmac_kernel.models import (
    ExternalSignInState,
    StaffSignInConnection,
    Tenant,
)
from dotmac_kernel.record_secrets import put_secret
from dotmac_kernel.web_deps import is_secure_request

logger = logging.getLogger(__name__)

STATE_COOKIE = "external_sign_in"
_STATE_SECONDS = 10 * 60
#: Portals have no switch of their own yet, so only staff may sign in this way.
STAFF_AUDIENCE: Final = "staff"
_SIGN_IN: Final = "sign_in"
_LINK: Final = "link"
_CONFIRM: Final = "confirm"


class Source(Protocol):
    """The connections of an app. A code names one connection."""

    def connections(self, db: Session, tenant_id: UUID) -> list[tuple[str, str, str]]:
        """``(code, name, issuer)`` of the sign-in connections that are on,
        for staff or not."""

    def codes(self, db: Session, tenant_id: UUID) -> Mapping[str, str]:
        """``{code: its name}`` of those switched on for staff and working."""

    def client(self, db: Session, tenant_id: UUID, code: str, redirect_uri: str) -> Any:
        """A client with ``start_login()`` and ``complete_login(code=,
        state_parameter=, stored_state=)``, or None."""


_sources: dict[str, Source] = {}


def install_sign_in_providers(sources: Mapping[str, Source]) -> None:
    """Said once at start by the app: ``{"staff": source}``."""
    if other := sorted(set(sources) - {STAFF_AUDIENCE}):
        raise ValueError(f"only staff sign in through a provider yet, not {other}")
    _sources.clear()
    _sources.update(sources)


@dataclass(frozen=True, slots=True)
class Proven:
    """What the provider proved, for the road the waiting row named."""

    code: str
    issuer: str
    subject: str
    claims: Mapping[str, Any]


def _client(
    request: Request,
    db: Session,
    tenant_id: UUID,
    audience: str,
    code: str,
    path: str,
) -> Any:
    source = _sources.get(audience)
    if source is None or code not in source.codes(db, tenant_id):
        return None
    address = str(request.base_url).rstrip("/") + path
    if settings.is_production and address.startswith("http://"):
        address = "https://" + address.removeprefix("http://")
    try:
        return source.client(db, tenant_id, code, address)
    except Exception as exc:  # the class name only: a message can carry secrets
        logger.warning("outside sign-in is unavailable: %s", type(exc).__name__)
        return None


def connections(db: Session, tenant_id: UUID) -> list[tuple[str, str, str]]:
    """Every sign-in connection of the app, for the page that switches them on."""
    source = _sources.get(STAFF_AUDIENCE)
    return [] if source is None else source.connections(db, tenant_id)


def providers_for(
    request: Request, db: Session, tenant_id: UUID, *, audience: str, path: str
) -> tuple[tuple[str, str], ...]:
    """``(code, name)`` of the connections that are on, for the page's links."""
    source = _sources.get(audience)
    if source is None:
        return ()
    return tuple(sorted(source.codes(db, tenant_id).items(), key=lambda item: item[1]))


def start(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    audience: str,
    code: str,
    path: str,
    party_id: UUID | None = None,
    session_id: UUID | None = None,
) -> RedirectResponse | None:
    """Send the browser to the provider. With a person and their session it is
    a link of their own account, and the provider is asked to sign them in
    afresh. None: no such provider, or it is down."""
    client = _client(request, db, tenant.id, audience, code, path)
    if client is None:
        return None
    try:
        redirect = client.start_login(**({"prompt": "login"} if party_id else {}))
    except Exception as exc:
        logger.warning("outside sign-in could not start: %s", type(exc).__name__)
        return None
    db.execute(
        update(ExternalSignInState)
        .where(
            ExternalSignInState.tenant_id == tenant.id,
            ExternalSignInState.state_id == redirect.state,
        )
        .values(
            purpose=_LINK if party_id else _SIGN_IN,
            party_id=party_id,
            session_id=session_id,
            connection_code=code,
        )
        .execution_options(synchronize_session=False)
    )
    response = RedirectResponse(url=redirect.url, status_code=303)
    response.set_cookie(
        key=STATE_COOKIE,
        value=f"{code}:{redirect.state}",
        httponly=True,
        secure=is_secure_request(request) or settings.is_production,
        samesite="lax",
        path=path or "/",
        max_age=_STATE_SECONDS,
    )
    return response


def linking(request: Request, db: Session, tenant_id: UUID) -> tuple[UUID, UUID] | None:
    """``(person, session)`` when the answer now arriving belongs to a link."""
    _, _, state = request.cookies.get(STATE_COOKIE, "").partition(":")
    row = db.scalars(
        select(ExternalSignInState).where(
            ExternalSignInState.tenant_id == tenant_id,
            ExternalSignInState.state_id == state,
        )
    ).first()
    if row is None or row.purpose != _LINK:
        return None
    if row.party_id is None or row.session_id is None:
        return None
    return row.party_id, row.session_id


def _answer(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    audience: str,
    code: str,
    state: str,
    path: str,
    purpose: str,
) -> Proven | None:
    connection, _, stored = request.cookies.get(STATE_COOKIE, "").partition(":")
    if not stored:
        return None
    waiting = db.scalar(
        select(ExternalSignInState.id).where(
            ExternalSignInState.tenant_id == tenant.id,
            ExternalSignInState.state_id == stored,
            ExternalSignInState.purpose == purpose,
            ExternalSignInState.connection_code == connection,
        )
    )
    client = _client(request, db, tenant.id, audience, connection, path)
    if waiting is None or client is None:
        return None
    try:
        found = client.complete_login(
            code=code, state_parameter=state, stored_state=stored
        )
    except Exception as exc:
        logger.warning("outside sign-in refused: %s", type(exc).__name__)
        return None
    subject = found.subject
    if subject != subject.strip() or not 0 < len(subject) <= 255:
        return None
    claims = dict(getattr(found, "claims", None) or {})
    row = db.scalars(
        select(StaffSignInConnection).where(
            StaffSignInConnection.tenant_id == tenant.id,
            StaffSignInConnection.code == connection,
            StaffSignInConnection.is_on.is_(True),
        )
    ).first()
    if row is None or (
        row.claim_name and str(claims.get(row.claim_name, "")) != row.claim_value
    ):
        return None
    return Proven(connection, found.issuer, subject, claims)


def finish(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    audience: str,
    code: str,
    state: str,
    path: str,
) -> ResolvedExternalIdentity | None:
    """The provider's answer to a sign-in; a link never ends here. None for every
    refusal alike. The caller makes the session in the same transaction and drops
    the state cookie."""
    proven = _answer(
        request,
        db,
        tenant,
        audience=audience,
        code=code,
        state=state,
        path=path,
        purpose=_SIGN_IN,
    )
    if proven is None:
        return None
    return finalize_external_login(
        db,
        tenant=tenant,
        provider_binding=proven.code,
        issuer=proven.issuer,
        subject=proven.subject,
    )


def hold_for_confirmation(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    code: str,
    state: str,
    path: str,
    party_id: UUID,
    session_id: UUID,
) -> bool:
    """The answer to a link, for the person and session that began it. The
    proven account waits on the server until they say it is theirs; nothing is
    signed in and nothing is linked."""
    if linking(request, db, tenant.id) != (party_id, session_id):
        return False
    proven = _answer(
        request,
        db,
        tenant,
        audience=STAFF_AUDIENCE,
        code=code,
        state=state,
        path=path,
        purpose=_LINK,
    )
    if proven is None:
        return False
    now = datetime.now(UTC)
    db.execute(
        delete(ExternalSignInState)
        .where(
            ExternalSignInState.tenant_id == tenant.id,
            ExternalSignInState.party_id == party_id,
            ExternalSignInState.purpose == _CONFIRM,
        )
        .execution_options(synchronize_session=False)
    )
    name, email = (str(proven.claims.get(key) or "") for key in ("name", "email"))
    row = ExternalSignInState(
        id=uuid4(),
        tenant_id=tenant.id,
        state_id=secrets.token_urlsafe(32),
        nonce="",
        redirect_uri="",
        return_to="",
        issued_at=int(now.timestamp()),
        expires_at=now + timedelta(seconds=_STATE_SECONDS),
        purpose=_CONFIRM,
        party_id=party_id,
        session_id=session_id,
        connection_code=proven.code,
        issuer=proven.issuer,
        subject=proven.subject,
        shown=f"{name} {email}".strip()[:400] or proven.subject,
    )
    put_secret(row, "code_verifier_secret_sealed", "none")
    db.add(row)
    db.flush()
    return True


def waiting_link(
    db: Session, tenant_id: UUID, *, party_id: UUID, session_id: UUID
) -> ExternalSignInState | None:
    """The proven account waiting for this person, in this very session."""
    return db.scalars(
        select(ExternalSignInState).where(
            ExternalSignInState.tenant_id == tenant_id,
            ExternalSignInState.purpose == _CONFIRM,
            ExternalSignInState.party_id == party_id,
            ExternalSignInState.session_id == session_id,
            ExternalSignInState.expires_at > datetime.now(UTC),
        )
    ).first()
