"""Flush-only remote-access admission and evidence owner."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, NothingInstalled, partner
from dotmac_kernel.errors import ConflictError
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_remote_access import notices
from dotmac_remote_access.contracts import RemoteAccessIntent, RemoteAccessRequestInput
from dotmac_remote_access.models import (
    GIVEN,
    GrantState,
    RemoteAccessGrant,
    RemoteAccessObservation,
    RemoteAccessRequest,
)
from dotmac_remote_access.settings import TELL_AFTER_MINUTES

#: What reaches a device for this module; one module at a time answers.
CARRIER_POINT = "remote_access.carrier"


class Carrier(Protocol):
    def running(self) -> bool:
        """Whether access may be given now; shutting goes on either way."""
        ...

    def wish(
        self,
        db: Session,
        tenant_id: UUID,
        target_ref: str,
        *,
        opened: bool,
        until: datetime,
        actor_ref: str,
        now: datetime,
    ) -> None:
        """Ask for the device to be opened or shut; ``ValueError`` when it
        can't be asked. ``until``: for a device that can end access itself."""
        ...

    def confirmed(
        self,
        db: Session,
        tenant_id: UUID,
        target_ref: str,
        *,
        opened: bool,
        until: datetime,
    ) -> bool:
        """Whether the device itself said it is so. Where not, it is read
        again in its turn."""
        ...

    def why_not_shut(self, db: Session, tenant_id: UUID, target_ref: str) -> str:
        """What stops anything being sent to shut it now, in words, or ""."""
        ...

    def sends_through(self) -> frozenset[str]:
        """The schemas of what the carrier sends through: with one of them
        switched off nothing reaches a device, not even to shut it."""
        ...


def _carrier() -> Carrier | None:
    try:
        return partner(CARRIER_POINT)
    except (ContributionError, NothingInstalled, ConflictError):
        return None


def sends_through() -> frozenset[str]:
    """What the carrier in use says it sends through; nothing with no carrier."""
    carrier = _carrier()
    return carrier.sends_through() if carrier else frozenset()


MAX_GRANT_TTL = timedelta(hours=8)


_LOG = logging.getLogger(__name__)


class AccessRefused(ValueError):
    """A remote-access transition fails closed."""


def _aware(value: datetime, name: str) -> None:
    if value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def create_request(
    db: Session,
    *,
    tenant_id: UUID,
    command: RemoteAccessRequestInput,
    requested_at: datetime,
) -> RemoteAccessRequest:
    _aware(requested_at, "requested_at")
    scopes = sorted(set(command.scopes))
    if (
        not all(
            (
                command.request_key.strip(),
                command.target_ref.strip(),
                command.purpose.strip(),
                command.requester_ref.strip(),
            )
        )
        or not scopes
    ):
        raise AccessRefused(
            "target, purpose, requester and least-privilege scope are required"
        )
    digest = _digest(
        {
            "target_ref": command.target_ref,
            "purpose": command.purpose,
            "scopes": scopes,
            "requester_ref": command.requester_ref,
        }
    )
    existing = db.scalar(
        select(RemoteAccessRequest).where(
            RemoteAccessRequest.tenant_id == tenant_id,
            RemoteAccessRequest.request_key == command.request_key,
        )
    )
    if existing:
        if existing.request_digest != digest:
            raise AccessRefused("request key reused with different content")
        return existing
    row = RemoteAccessRequest(
        tenant_id=tenant_id,
        request_key=command.request_key,
        request_digest=digest,
        target_ref=command.target_ref,
        purpose=command.purpose,
        scopes=scopes,
        requester_ref=command.requester_ref,
        status="pending",
        requested_at=requested_at,
    )
    db.add(row)
    db.flush()
    return row


def admit_request(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    approval_evidence_ref: str,
    approved_request_digest: str,
    duration: timedelta,
    admitted_at: datetime,
) -> tuple[RemoteAccessGrant, RemoteAccessIntent]:
    _aware(admitted_at, "admitted_at")
    request = db.scalar(
        select(RemoteAccessRequest).where(
            RemoteAccessRequest.tenant_id == tenant_id,
            RemoteAccessRequest.id == request_id,
        )
    )
    if request is None or request.status != "pending":
        raise AccessRefused("pending request not found")
    if request.request_digest != approved_request_digest:
        raise AccessRefused("approval digest does not bind the exact request")
    if (
        not approval_evidence_ref.strip()
        or duration <= timedelta(0)
        or duration > MAX_GRANT_TTL
    ):
        raise AccessRefused("finite grant duration exceeds the policy ceiling")
    # given and carried out together, or not given
    with conflict_savepoint(db):
        request.status = "admitted"
        request.approval_evidence_ref = approval_evidence_ref
        request.approved_at = admitted_at
        grant = RemoteAccessGrant(
            tenant_id=tenant_id,
            request_id=request.id,
            target_ref=request.target_ref,
            scopes=list(request.scopes),
            status=GrantState.OPENING,
            admitted_at=admitted_at,
            expires_at=admitted_at + duration,
        )
        db.add(grant)
        db.flush()
        intent = _intent(grant, "activate")
        if carrier := _carrier():
            if not carrier.running():
                raise AccessRefused("nothing running can reach the device")
            try:
                carrier.wish(
                    db,
                    tenant_id,
                    grant.target_ref,
                    opened=True,
                    until=_latest_end(db, grant),
                    actor_ref=approval_evidence_ref,
                    now=admitted_at,
                )
            except ValueError as exc:
                raise AccessRefused(f"can't be carried out: {exc}") from None
    return grant, intent


def _intent(grant: RemoteAccessGrant, action: str) -> RemoteAccessIntent:
    return RemoteAccessIntent(
        f"remote-access:{grant.id}:{action}",
        action,
        grant.id,
        grant.target_ref,
        tuple(grant.scopes),
    )


def revoke_grant(
    db: Session,
    *,
    tenant_id: UUID,
    grant_id: UUID,
    revoked_at: datetime,
    actor_ref: str,
    reason: str,
) -> RemoteAccessIntent:
    _aware(revoked_at, "revoked_at")
    grant = db.scalar(
        select(RemoteAccessGrant)
        .where(
            RemoteAccessGrant.tenant_id == tenant_id, RemoteAccessGrant.id == grant_id
        )
        .with_for_update()
    )
    if grant is None or grant.status not in GIVEN:
        raise AccessRefused("active grant not found")
    if not actor_ref.strip() or not reason.strip():
        raise AccessRefused("revocation actor and reason are required")
    _end(db, grant, reason=reason, actor_ref=actor_ref, at=revoked_at)
    return _intent(grant, "revoke")


def expire_grants(
    db: Session, *, tenant_id: UUID, as_of: datetime
) -> tuple[RemoteAccessIntent, ...]:
    _aware(as_of, "as_of")
    rows = db.scalars(
        select(RemoteAccessGrant)
        .where(
            RemoteAccessGrant.tenant_id == tenant_id,
            RemoteAccessGrant.status.in_(GIVEN),
            RemoteAccessGrant.expires_at <= as_of,
        )
        .with_for_update()
    ).all()
    intents = []
    for grant in rows:
        _end(db, grant, reason="expired", actor_ref="expired", at=as_of)
        intents.append(_intent(grant, "revoke"))
    return tuple(intents)


def end_by_hand(
    db: Session, *, tenant_id: UUID, grant_id: UUID, reason: str
) -> RemoteAccessGrant:
    """For a device that will not answer again. The wish to shut it stays with
    whoever carries it, so it is shut should it come back."""
    grant = db.scalar(
        select(RemoteAccessGrant)
        .where(
            RemoteAccessGrant.tenant_id == tenant_id, RemoteAccessGrant.id == grant_id
        )
        .with_for_update()
    )
    if grant is None or grant.status != GrantState.NOT_CONFIRMED_CLOSED:
        raise AccessRefused("only an unconfirmed closing is ended by hand")
    if not reason.strip():
        raise AccessRefused("a reason is required")
    grant.status = GrantState.ENDED_BY_HAND
    grant.revocation_reason = reason
    db.flush()
    return grant


def _latest_end(db: Session, grant: RemoteAccessGrant) -> datetime:
    """A device that ends access itself is told the latest end of all the grants
    holding it open."""
    ends = db.scalar(
        select(func.max(RemoteAccessGrant.expires_at)).where(
            RemoteAccessGrant.tenant_id == grant.tenant_id,
            RemoteAccessGrant.target_ref == grant.target_ref,
            RemoteAccessGrant.status.in_(GIVEN),
        )
    )
    return max(_utc(ends or grant.expires_at), _utc(grant.expires_at))


#: Kept on the grant and shown to staff while asking the device fails.
SHUT_FAILED: Final = "The device could not be asked to shut: tried again"
SHORTEN_FAILED: Final = "The device's end time could not be shortened: tried again"


def _covered(db: Session, grant: RemoteAccessGrant, at: datetime) -> bool:
    """Another grant still opens the same device: shutting it is that one's."""
    other = db.scalar(
        select(RemoteAccessGrant.id)
        .where(
            RemoteAccessGrant.tenant_id == grant.tenant_id,
            RemoteAccessGrant.target_ref == grant.target_ref,
            RemoteAccessGrant.id != grant.id,
            RemoteAccessGrant.status.in_(GIVEN),
            RemoteAccessGrant.expires_at > at,
        )
        .limit(1)
    )
    return other is not None


def _shut(
    db: Session, grant: RemoteAccessGrant, carrier: Carrier, by: str, at: datetime
) -> str:
    """Ask again; asking the same thing twice sends nothing twice. Returns why
    it could not be asked, else ""."""
    try:
        with conflict_savepoint(db):
            carrier.wish(
                db,
                grant.tenant_id,
                grant.target_ref,
                opened=False,
                until=_utc(grant.expires_at),
                actor_ref=by,
                now=at,
            )
    except ValueError:
        _LOG.exception("remote access ended but not carried out: %s", grant.id)
        return SHUT_FAILED
    return ""


def _shorten(
    db: Session, grant: RemoteAccessGrant, carrier: Carrier, by: str, at: datetime
) -> str:
    """The device stays open for the grants that are left, and no longer than
    the latest of them: its own end is wished again."""
    latest = db.scalar(
        select(func.max(RemoteAccessGrant.expires_at)).where(
            RemoteAccessGrant.tenant_id == grant.tenant_id,
            RemoteAccessGrant.target_ref == grant.target_ref,
            RemoteAccessGrant.id != grant.id,
            RemoteAccessGrant.status.in_(GIVEN),
            RemoteAccessGrant.expires_at > at,
        )
    )
    if latest is None:
        return ""
    try:
        with conflict_savepoint(db):
            carrier.wish(
                db,
                grant.tenant_id,
                grant.target_ref,
                opened=True,
                until=_utc(latest),
                actor_ref=by,
                now=at,
            )
    except ValueError:
        _LOG.exception("remote access not shortened on the device: %s", grant.id)
        return SHORTEN_FAILED
    return ""


def _end(
    db: Session,
    grant: RemoteAccessGrant,
    *,
    reason: str,
    actor_ref: str,
    at: datetime,
) -> None:
    """The permission ends now. Whether the device is shut is the device's to
    say: until it does, the grant says it is not confirmed."""
    grant.status = GrantState.NOT_CONFIRMED_CLOSED
    grant.revoked_at = at
    grant.revocation_reason = reason
    db.flush()
    # while another grant holds the same device open it stays unconfirmed, and
    # the closing is asked once that one ends
    covered = _covered(db, grant, at)
    if carrier := _carrier():
        failed = (_shorten if covered else _shut)(db, grant, carrier, actor_ref, at)
        grant.closing_blocked = failed or None
        db.flush()


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _giver(request: RemoteAccessRequest | None) -> UUID | None:
    said = (request.approval_evidence_ref or "") if request else ""
    if not said.startswith("party:"):
        return None
    try:
        return UUID(said.removeprefix("party:"))
    except ValueError:
        return None


def _say_never_open(grant: RemoteAccessGrant) -> None:
    """A closed grant the device never confirmed open says so."""
    said = grant.revocation_reason
    note = f"{said}; never confirmed open" if said else "never confirmed open"
    grant.revocation_reason = note[-2000:]


def follow(db: Session, *, tenant_id: UUID, now: datetime) -> dict[str, int]:
    """Ask what each unsettled grant's device has confirmed, try shutting again,
    and tell the person who gave one that stays unconfirmed too long. Closing
    asks nothing about whether new access may still be given."""
    counts = {"opened": 0, "closed": 0, "told": 0}
    rows = db.scalars(
        select(RemoteAccessGrant)
        .where(
            RemoteAccessGrant.tenant_id == tenant_id,
            RemoteAccessGrant.status.in_(
                (GrantState.OPENING, GrantState.NOT_CONFIRMED_CLOSED)
            ),
        )
        .order_by(RemoteAccessGrant.admitted_at)
        .with_for_update()
    ).all()
    if not rows:
        return counts
    carrier = _carrier()
    wait = timedelta(minutes=int(resolve(db, TELL_AFTER_MINUTES, tenant_id=tenant_id)))
    for grant in rows:
        opened = grant.status == GrantState.OPENING
        failed = ""
        covered = not opened and _covered(db, grant, now)
        if covered and carrier is not None:
            failed = _shorten(db, grant, carrier, "remote_access", now)
            grant.closing_blocked = failed or None
        if covered and not failed:
            continue
        if carrier is not None and not covered:
            if not opened:
                failed = _shut(db, grant, carrier, "remote_access", now)
            # a closing that could not be asked is not confirmed by a device
            # that merely reads shut
            if not failed and carrier.confirmed(
                db,
                tenant_id,
                grant.target_ref,
                opened=opened,
                until=_latest_end(db, grant),
            ):
                if opened:
                    grant.status, grant.confirmed_at = GrantState.OPEN, now
                    counts["opened"] += 1
                else:
                    grant.status, grant.closed_at = GrantState.CLOSED, now
                    grant.closing_blocked = None
                    if grant.confirmed_at is None:
                        _say_never_open(grant)
                    counts["closed"] += 1
                continue
            if not opened:
                why = failed or carrier.why_not_shut(db, tenant_id, grant.target_ref)
                grant.closing_blocked = why[:200] or None
        if opened or grant.told_at is not None or grant.revoked_at is None:
            continue
        if now - _utc(grant.revoked_at) < wait:
            continue
        giver = _giver(db.get(RemoteAccessRequest, grant.request_id))
        if giver is not None and notices.tell_giver(
            db,
            tenant_id,
            key=f"remote-access:{grant.id}:not-confirmed",
            device=grant.target_ref,
            giver=giver,
            now=now,
        ):
            grant.told_at = now
            counts["told"] += 1
        else:
            _LOG.error("nobody told: access not confirmed closed: %s", grant.id)
    db.flush()
    return counts


def end_all(db: Session, *, tenant_id: UUID, at: datetime) -> int:
    """With the module switched off nobody can end one by hand, so every open
    grant ends at once and is closed like any other."""
    rows = db.scalars(
        select(RemoteAccessGrant)
        .where(
            RemoteAccessGrant.tenant_id == tenant_id,
            RemoteAccessGrant.status.in_(GIVEN),
        )
        .with_for_update()
    ).all()
    # all of them end before any is shut, so that none holds another open
    for grant in rows:
        grant.status = GrantState.NOT_CONFIRMED_CLOSED
    db.flush()
    for grant in rows:
        _end(db, grant, reason="switched off", actor_ref="switched off", at=at)
    return len(rows)


def held_open(db: Session, *, tenant_id: UUID) -> int:
    """Grants that are open or not confirmed closed: what this module still
    guards. One ended by hand is no longer guarded."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(RemoteAccessGrant)
            .where(
                RemoteAccessGrant.tenant_id == tenant_id,
                RemoteAccessGrant.status.not_in(
                    (GrantState.CLOSED, GrantState.ENDED_BY_HAND)
                ),
            )
        )
        or 0
    )


def held_devices(db: Session, *, tenant_id: UUID) -> tuple[int, int, datetime | None]:
    """Devices with access given, devices not confirmed closed, and since when
    the oldest of those waits."""
    rows = db.execute(
        select(
            RemoteAccessGrant.target_ref,
            RemoteAccessGrant.status,
            RemoteAccessGrant.revoked_at,
        ).where(
            RemoteAccessGrant.tenant_id == tenant_id,
            RemoteAccessGrant.status.not_in(
                (GrantState.CLOSED, GrantState.ENDED_BY_HAND)
            ),
        )
    ).all()
    given = {row.target_ref for row in rows if row.status in GIVEN}
    waiting = [row for row in rows if row.status not in GIVEN]
    since = min((_utc(r.revoked_at) for r in waiting if r.revoked_at), default=None)
    return len(given), len({row.target_ref for row in waiting}), since


def record_observation(
    db: Session,
    *,
    tenant_id: UUID,
    grant_id: UUID,
    observation_key: str,
    action: str,
    outcome: str,
    observed_at: datetime,
    evidence_ref: str,
) -> RemoteAccessObservation:
    _aware(observed_at, "observed_at")
    grant = db.scalar(
        select(RemoteAccessGrant.id).where(
            RemoteAccessGrant.tenant_id == tenant_id, RemoteAccessGrant.id == grant_id
        )
    )
    if grant is None:
        raise AccessRefused("grant not found")
    digest = _digest(
        {
            "grant_id": str(grant_id),
            "action": action,
            "outcome": outcome,
            "observed_at": observed_at.isoformat(),
            "evidence_ref": evidence_ref,
        }
    )
    existing = db.scalar(
        select(RemoteAccessObservation).where(
            RemoteAccessObservation.tenant_id == tenant_id,
            RemoteAccessObservation.observation_key == observation_key,
        )
    )
    if existing:
        if existing.observation_digest != digest:
            raise AccessRefused("observation key reused with different content")
        return existing
    row = RemoteAccessObservation(
        tenant_id=tenant_id,
        grant_id=grant_id,
        observation_key=observation_key,
        observation_digest=digest,
        action=action,
        outcome=outcome,
        observed_at=observed_at,
        evidence_ref=evidence_ref,
    )
    db.add(row)
    db.flush()
    return row


__all__ = [
    "AccessRefused",
    "MAX_GRANT_TTL",
    "admit_request",
    "create_request",
    "expire_grants",
    "record_observation",
    "revoke_grant",
]


def available() -> bool:
    """Whether something running can reach a device: until then access is
    neither asked for nor given, since a grant would open nothing."""
    carrier = _carrier()
    return carrier is not None and carrier.running()


def refuse_request(db: Session, *, tenant_id: UUID, request_id: UUID) -> None:
    """Asked and not given."""
    request = db.scalar(
        select(RemoteAccessRequest)
        .where(
            RemoteAccessRequest.tenant_id == tenant_id,
            RemoteAccessRequest.id == request_id,
        )
        .with_for_update()
    )
    if request is None or request.status != "pending":
        raise AccessRefused("pending request not found")
    request.status = "refused"
    db.flush()


def recent(
    db: Session, *, tenant_id: UUID, limit: int = 100
) -> tuple[tuple[RemoteAccessRequest, RemoteAccessGrant | None], ...]:
    rows = db.execute(
        select(RemoteAccessRequest, RemoteAccessGrant)
        .outerjoin(
            RemoteAccessGrant,
            (RemoteAccessGrant.tenant_id == RemoteAccessRequest.tenant_id)
            & (RemoteAccessGrant.request_id == RemoteAccessRequest.id),
        )
        .where(RemoteAccessRequest.tenant_id == tenant_id)
        .order_by(RemoteAccessRequest.requested_at.desc())
        .limit(limit)
    )
    return tuple((row[0], row[1]) for row in rows)


def is_open(grant: RemoteAccessGrant, *, at: datetime) -> bool:
    """A grant ends by itself at its time, whether or not the job has run."""
    end = grant.expires_at
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return grant.status in GIVEN and end > at
