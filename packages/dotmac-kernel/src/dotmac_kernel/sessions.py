"""Sign-in sessions: how long they live, renewal, the person's own list, ending.

A session has a fixed end (`expires_at`) and, sooner, an idle end that use moves
forward. A renewal changes the token; the old one works for a short grace so two
tabs do not sign each other out, and used after that it ends the session,
because somebody else holds a copy. Ending is a column on the row, read on every
request, so it takes effect at once. Nothing here commits, except the ending of
a reused token, which must outlive the refused request.

A connection that stays open after it was admitted (a stream, a websocket) calls
`still_live` before it sends anything more.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from dotmac_kernel import access_holds, push_addresses
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.models import AuthSession, PartyRoleGrant, Role, SessionRoleLimit
from dotmac_kernel.security import (
    decode_access_token,
    hash_token,
    issue_access_token,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

logger = logging.getLogger(__name__)

#: `last_seen_at` is written at most this often.
_TOUCH_EVERY = timedelta(minutes=1)


def _number(
    key: str, default: int, least: int, most: int, label: str
) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain.auth,
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        min_value=least,
        max_value=most,
        label=label,
        description=label,
    )


IDLE_MINUTES = _number(
    "session_idle_minutes", 60, 5, 24 * 60, "Sign out after no use (minutes)"
)
LONGEST_MINUTES = _number(
    "session_longest_minutes",
    12 * 60,
    5,
    30 * 24 * 60,
    "Longest session (minutes)",
)
GRACE_SECONDS = _number(
    "session_renewal_grace_seconds",
    60,
    0,
    300,
    "Old token still works after renewal (seconds)",
)

register_specs([IDLE_MINUTES, LONGEST_MINUTES, GRACE_SECONDS])


def seconds_left(token: str) -> int:
    """For the cookie that carries `token`: it lasts as long as the session may."""
    claims = decode_access_token(token) or {}
    return max(0, int(claims.get("exp", 0) - datetime.now(UTC).timestamp()))


def aware(value: datetime) -> datetime:
    """SQLite gives moments back without their zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _limit(
    db: Session,
    tenant_id: UUID,
    party_id: UUID | None,
    spec: SettingSpec[int],
    column: Any,
) -> timedelta:
    """The shortest limit a role of the person sets; else the company's."""
    own = None
    if party_id is not None:
        own = db.scalar(
            select(func.min(column))
            .select_from(SessionRoleLimit)
            .join(
                Role,
                (Role.tenant_id == SessionRoleLimit.tenant_id)
                & (Role.slug == SessionRoleLimit.role_slug),
            )
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.tenant_id == Role.tenant_id)
                & (PartyRoleGrant.role_id == Role.id),
            )
            .where(
                SessionRoleLimit.tenant_id == tenant_id,
                PartyRoleGrant.party_id == party_id,
            )
        )
    return timedelta(minutes=own or resolve(db, spec, tenant_id=tenant_id))


def longest(db: Session, tenant_id: UUID, party_id: UUID | None = None) -> timedelta:
    column = SessionRoleLimit.longest_minutes
    return _limit(db, tenant_id, party_id, LONGEST_MINUTES, column)


def _idle_end(
    db: Session, tenant_id: UUID, party_id: UUID, now: datetime, end: datetime
) -> datetime:
    column = SessionRoleLimit.idle_minutes
    return min(now + _limit(db, tenant_id, party_id, IDLE_MINUTES, column), end)


def set_role_limits(
    db: Session,
    *,
    tenant_id: UUID,
    role_slug: str,
    idle_minutes: int | None,
    longest_minutes: int | None,
) -> None:
    """A role's own limits, or None for the company's. The caller guards and
    audits. Sessions already made keep their end until they are next used."""
    for value, spec in (
        (idle_minutes, IDLE_MINUTES),
        (longest_minutes, LONGEST_MINUTES),
    ):
        if value is not None and not (
            (spec.min_value or 0) <= value <= (spec.max_value or value)
        ):
            raise ValueError(
                f"{spec.label}: between {spec.min_value} and {spec.max_value}"
            )
    db.execute(
        delete(SessionRoleLimit).where(
            SessionRoleLimit.tenant_id == tenant_id,
            SessionRoleLimit.role_slug == role_slug,
        )
    )
    if idle_minutes is not None or longest_minutes is not None:
        db.add(
            SessionRoleLimit(
                tenant_id=tenant_id,
                role_slug=role_slug,
                idle_minutes=idle_minutes,
                longest_minutes=longest_minutes,
            )
        )
    db.flush()


def role_limits(db: Session, tenant_id: UUID) -> dict[str, SessionRoleLimit]:
    return {
        row.role_slug: row
        for row in db.scalars(
            select(SessionRoleLimit).where(SessionRoleLimit.tenant_id == tenant_id)
        )
    }


def new_session(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    ip: str | None = None,
    user_agent: str | None = None,
    second_step_at: datetime | None = None,
    second_step_device: bool | None = None,
    began: str | None = None,
    external_identity_binding_id: UUID | None = None,
) -> tuple[str, dict[str, Any]]:
    """The token and the column values of a new session row. The caller inserts
    them, so this stays inside the caller's own write discipline."""
    now = datetime.now(UTC)
    token, expires_at = issue_access_token(
        party_id, tenant_id, expires_at=now + longest(db, tenant_id, party_id)
    )
    agent = "".join(ch for ch in (user_agent or "") if ch.isprintable())[:400]
    return token, {
        "tenant_id": tenant_id,
        "party_id": party_id,
        "token_hash": hash_token(token),
        "expires_at": expires_at,
        "last_seen_at": now,
        "idle_expires_at": _idle_end(db, tenant_id, party_id, now, expires_at),
        "ip": ip[:64] if ip else None,
        "user_agent": agent or None,
        "second_step_at": second_step_at,
        "second_step_device": second_step_device,
        "began": began,
        "external_identity_binding_id": external_identity_binding_id,
    }


def _live(tenant_id: UUID, now: datetime) -> tuple:
    return (
        AuthSession.tenant_id == tenant_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
        or_(AuthSession.idle_expires_at.is_(None), AuthSession.idle_expires_at > now),
    )


def find(db: Session, *, tenant_id: UUID, token: str) -> AuthSession | None:
    """The working session behind `token`, or None. A token replaced by a renewal
    counts only within the grace; after it the session is ended here."""
    now = datetime.now(UTC)
    digest = hash_token(token)
    session = db.scalars(
        select(AuthSession)
        .where(
            *_live(tenant_id, now),
            or_(
                AuthSession.token_hash == digest,
                AuthSession.previous_token_hash == digest,
            ),
        )
        .execution_options(populate_existing=True)
    ).first()
    if session is None or session.token_hash == digest:
        return session
    grace = timedelta(seconds=resolve(db, GRACE_SECONDS, tenant_id=tenant_id))
    if session.token_rotated_at and aware(session.token_rotated_at) + grace > now:
        return session
    _end_reused(tenant_id, session.id, session.party_id)
    return None


def _end_reused(tenant_id: UUID, session_id: UUID, party_id: UUID) -> None:
    """In its own transaction: the refused request rolls its own one back."""
    from dotmac_kernel.session_runtime import resolve_database_runtime

    logger.warning("a replaced sign-in token was used again: the session is ended")
    with resolve_database_runtime().tenant_session(tenant_id) as db:
        end_sessions(
            db,
            tenant_id=tenant_id,
            party_id=party_id,
            reason="token_reused",
            session_id=session_id,
        )
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="service",
            actor_id="kernel.sessions",
            action="session.token_reused",
            entity_type="auth_session",
            entity_id=str(session_id),
            details={"party_id": str(party_id)},
        )


def touch(db: Session, session: AuthSession) -> None:
    """Somebody is using the session: move its idle end. A row locked by another
    transaction is skipped, so this never waits for one."""
    now = datetime.now(UTC)
    seen = session.last_seen_at
    if seen is None or now - aware(seen) < _TOUCH_EVERY:
        return
    free = (
        select(AuthSession.id)
        .where(AuthSession.tenant_id == session.tenant_id, AuthSession.id == session.id)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        update(AuthSession)
        .where(AuthSession.id.in_(free), AuthSession.revoked_at.is_(None))
        .values(
            last_seen_at=now,
            idle_expires_at=_idle_end(
                db,
                session.tenant_id,
                session.party_id,
                now,
                aware(session.expires_at),
            ),
        )
        .execution_options(synchronize_session=False)
    )


def renew(db: Session, *, tenant_id: UUID, token: str) -> tuple[str, datetime] | None:
    """A new token for the same session and the same fixed end, or None when
    `token` is not the current token of a working session or the person is held."""
    now = datetime.now(UTC)
    session = db.scalars(
        select(AuthSession)
        .where(*_live(tenant_id, now), AuthSession.token_hash == hash_token(token))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if session is None or access_holds.current(db, tenant_id, session.party_id):
        return None
    new, end = issue_access_token(
        session.party_id, tenant_id, expires_at=aware(session.expires_at)
    )
    session.previous_token_hash = session.token_hash
    session.token_hash = hash_token(new)
    session.token_rotated_at = now
    session.last_seen_at = now
    session.idle_expires_at = _idle_end(db, tenant_id, session.party_id, now, end)
    db.flush()
    return new, end


def still_live(db: Session, *, tenant_id: UUID, session_id: UUID) -> bool:
    """For a connection that stays open: may it still send?"""
    party_id = db.scalar(
        select(AuthSession.party_id).where(
            *_live(tenant_id, datetime.now(UTC)), AuthSession.id == session_id
        )
    )
    if party_id is None:
        return False
    held = access_holds.current(db, tenant_id, party_id)
    return held is None or held.read_only


def own_sessions(db: Session, *, tenant_id: UUID, party_id: UUID) -> list[AuthSession]:
    """The person's sessions that still work, newest first."""
    return list(
        db.scalars(
            select(AuthSession)
            .where(
                *_live(tenant_id, datetime.now(UTC)),
                AuthSession.party_id == party_id,
            )
            .order_by(AuthSession.created_at.desc(), AuthSession.id)
        )
    )


def is_current(session: AuthSession, token: str | None) -> bool:
    if not token:
        return False
    digest = hash_token(token)
    return digest in (session.token_hash, session.previous_token_hash)


def end_sessions(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    reason: str,
    session_id: UUID | None = None,
) -> int:
    """End every session of the person, or the one named. Returns how many."""
    only = () if session_id is None else (AuthSession.id == session_id,)
    ended = db.execute(
        update(AuthSession)
        .where(
            AuthSession.tenant_id == tenant_id,
            AuthSession.party_id == party_id,
            AuthSession.revoked_at.is_(None),
            *only,
        )
        .values(revoked_at=datetime.now(UTC), revoked_reason=reason)
        .returning(AuthSession.id)
        .execution_options(synchronize_session=False)
    )
    ids = [row[0] for row in ended.all()]
    push_addresses.forget(db, tenant_id=tenant_id, session_ids=ids)
    return len(ids)


__all__ = [
    "GRACE_SECONDS",
    "IDLE_MINUTES",
    "LONGEST_MINUTES",
    "aware",
    "end_sessions",
    "find",
    "is_current",
    "longest",
    "new_session",
    "own_sessions",
    "role_limits",
    "seconds_left",
    "set_role_limits",
    "renew",
    "still_live",
    "touch",
]
