"""Holds: somebody on leave reads and changes nothing; somebody suspended does
nothing, or reaches the way in and reads only what is their own (`own_only`).
A hold is read on every
request, so it needs no job to start or end,
and it takes no role away. Nothing here commits.

Who may place or lift one is the caller's decision. A hold that would leave
nobody able to administer the company is refused (`role_rights`), and only a
Super administrator holds one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.models import AccessHold
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_rights import (
    RoleRightsRefusal,
    keeping_an_administrator,
    require_may_act_on_super,
)


class HoldRefused(RuntimeError):
    """Nothing was changed."""


def current(db: Session, tenant_id: UUID, party_id: UUID) -> AccessHold | None:
    """The hold that applies now; the strictest wins."""
    now = datetime.now(UTC)
    return db.scalars(
        select(AccessHold)
        .where(
            AccessHold.tenant_id == tenant_id,
            AccessHold.party_id == party_id,
            AccessHold.lifted_at.is_(None),
            AccessHold.starts_at <= now,
            or_(AccessHold.ends_at.is_(None), AccessHold.ends_at > now),
        )
        .order_by(AccessHold.read_only, AccessHold.own_only.desc())
        .limit(1)
    ).first()


def held(db: Session, tenant_id: UUID) -> set[UUID]:
    """Everybody who has a hold now, of any kind."""
    now = datetime.now(UTC)
    return set(
        db.scalars(
            select(AccessHold.party_id).where(
                AccessHold.tenant_id == tenant_id,
                AccessHold.lifted_at.is_(None),
                AccessHold.starts_at <= now,
                or_(AccessHold.ends_at.is_(None), AccessHold.ends_at > now),
            )
        )
    )


#: Who may not work: suspended here (`own_only`), or held completely (suspended
#: in another application, a held leaver). Leave (reads everything) is not it.
_SHUT_OUT = or_(AccessHold.own_only.is_(True), AccessHold.read_only.is_(False))


def suspended(db: Session, tenant_id: UUID) -> set[UUID]:
    """Everybody suspended or held completely now; leave is not it."""
    now = datetime.now(UTC)
    return set(
        db.scalars(
            select(AccessHold.party_id).where(
                AccessHold.tenant_id == tenant_id,
                _SHUT_OUT,
                AccessHold.lifted_at.is_(None),
                AccessHold.starts_at <= now,
                or_(AccessHold.ends_at.is_(None), AccessHold.ends_at > now),
            )
        )
    )


def _audit(
    db: Session, action: str, hold: AccessHold, actor_party_id: UUID | None
) -> None:
    write_audit_event(
        db,
        tenant_id=hold.tenant_id,
        actor_type="user" if actor_party_id else "service",
        actor_id=str(actor_party_id) if actor_party_id else "kernel.access_holds",
        actor_party_id=actor_party_id,
        action=action,
        entity_type="access_hold",
        entity_id=str(hold.id),
        details={"party_id": str(hold.party_id), "read_only": hold.read_only},
    )


def place(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    read_only: bool,
    reason: str,
    actor_party_id: UUID | None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    own_only: bool = False,
    source_suspension: bool = False,
) -> AccessHold:
    """Put somebody on leave (`read_only`) or suspend them. A suspension that has
    begun also ends their sessions, so lifting it does not revive them.

    ``source_suspension``: another application this one is told by says they are
    suspended. No person acts, so it holds a Super administrator too; the last
    one is still refused. With a person acting it changes nothing."""
    if own_only and not read_only:
        raise HoldRefused("a hold that reads what is one's own reads only")
    from dotmac_kernel.sessions import end_sessions

    now = datetime.now(UTC)
    starts_at = starts_at or now
    if not reason.strip():
        raise HoldRefused("a hold needs a reason")
    if ends_at is not None and ends_at <= starts_at:
        raise HoldRefused("a hold must end after it begins")
    if actor_party_id == party_id:
        raise HoldRefused("nobody puts a hold on themselves")
    if not active_permissions().codes():
        raise HoldRefused(
            "the permission catalogue is not installed, so the last "
            "administrator cannot be told"
        )
    hold = AccessHold(
        tenant_id=tenant_id,
        party_id=party_id,
        read_only=read_only,
        own_only=own_only,
        reason=reason.strip()[:400],
        starts_at=starts_at,
        ends_at=ends_at,
        placed_by=actor_party_id,
    )
    try:
        if actor_party_id is not None or not source_suspension:
            require_may_act_on_super(db, tenant_id, actor_party_id, party_id)
        with keeping_an_administrator(db, tenant_id):
            db.add(hold)
    except RoleRightsRefusal as exc:
        raise HoldRefused(str(exc)) from exc
    if (own_only or not read_only) and starts_at <= now:
        end_sessions(db, tenant_id=tenant_id, party_id=party_id, reason="suspended")
    _audit(db, "access.hold_placed", hold, actor_party_id)
    return hold


def lift(
    db: Session, *, tenant_id: UUID, hold_id: UUID, actor_party_id: UUID | None
) -> bool:
    hold = db.scalars(
        select(AccessHold)
        .where(
            AccessHold.tenant_id == tenant_id,
            AccessHold.id == hold_id,
            AccessHold.lifted_at.is_(None),
        )
        .with_for_update()
    ).first()
    if hold is None or hold.party_id == actor_party_id:
        return False
    if actor_party_id is not None:  # the server command stays the way out
        try:
            require_may_act_on_super(db, tenant_id, actor_party_id, hold.party_id)
        except RoleRightsRefusal as exc:
            raise HoldRefused(str(exc)) from exc
    hold.lifted_at = datetime.now(UTC)
    db.flush()
    _audit(db, "access.hold_lifted", hold, actor_party_id)
    return True


__all__ = ["HoldRefused", "current", "lift", "place"]
