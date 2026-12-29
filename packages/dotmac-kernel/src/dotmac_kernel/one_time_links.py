"""One-time links: a random value, stored only as a hash, that works once.

It is short-lived, a newer one of the same purpose replaces it, and a password
change ends it (it is bound to the password as it was). The raw value is
returned to whoever sends it and is never stored, logged or audited, so a
message is made when it is sent, never queued with its link.

Nothing here commits, and `redeem` says only whose link it was: the caller does
the act in the same transaction.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.models import OneTimeLink, UserCredential
from dotmac_kernel.security import hash_token
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

PASSWORD_RESET = "password.reset"  # noqa: S105  # nosec B105 -- a purpose name
INVITATION = "account.invitation"

RESET_MINUTES: SettingSpec[int] = SettingSpec(
    domain=SettingDomain.auth,
    key="password_reset_link_minutes",
    value_type=SettingValueType.integer,
    default=60,
    min_value=10,
    max_value=24 * 60,
    label="Password reset link lasts (minutes)",
    description="Password reset link lasts (minutes)",
)
INVITATION_HOURS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain.auth,
    key="invitation_link_hours",
    value_type=SettingValueType.integer,
    default=72,
    min_value=1,
    max_value=14 * 24,
    label="Invitation link lasts (hours)",
    description="Invitation link lasts (hours)",
)

register_specs([RESET_MINUTES, INVITATION_HOURS])


def lifetime(db: Session, tenant_id: UUID, purpose: str) -> timedelta:
    if purpose == PASSWORD_RESET:
        return timedelta(minutes=resolve(db, RESET_MINUTES, tenant_id=tenant_id))
    if purpose == INVITATION:
        return timedelta(hours=resolve(db, INVITATION_HOURS, tenant_id=tenant_id))
    raise ValueError(f"no lifetime is declared for the purpose {purpose!r}")


def _stamp(db: Session, tenant_id: UUID, party_id: UUID) -> str:
    stored = db.scalar(
        select(UserCredential.password_hash).where(
            UserCredential.tenant_id == tenant_id,
            UserCredential.party_id == party_id,
        )
    )
    return hash_token(f"link-stamp:{stored or ''}")


def issue(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    purpose: str,
    requested_by: UUID | None = None,
) -> str:
    """The raw value of a new link; older ones of this purpose stop working. Who
    may ask for whose link is the caller's decision."""
    ends = datetime.now(UTC) + lifetime(db, tenant_id, purpose)
    db.execute(
        update(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.party_id == party_id,
            OneTimeLink.purpose == purpose,
            OneTimeLink.used_at.is_(None),
            OneTimeLink.superseded_at.is_(None),
        )
        .values(superseded_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    token = secrets.token_urlsafe(32)
    link = OneTimeLink(
        tenant_id=tenant_id,
        party_id=party_id,
        purpose=purpose,
        token_hash=hash_token(token),
        stamp=_stamp(db, tenant_id, party_id),
        expires_at=ends,
        requested_by=requested_by,
    )
    db.add(link)
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user" if requested_by else "service",
        actor_id=str(requested_by) if requested_by else "kernel.one_time_links",
        actor_party_id=requested_by,
        action="one_time_link.issued",
        entity_type="one_time_link",
        entity_id=str(link.id),
        details={"party_id": str(party_id), "purpose": purpose},
    )
    return token


def still_fits(db: Session, *, tenant_id: UUID, token: str) -> bool:
    """Whether the password is still the one this link was made against. For the
    caller that has since taken the person's lock: another link may have changed
    the password while it waited."""
    row = db.execute(
        select(OneTimeLink.party_id, OneTimeLink.stamp).where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.token_hash == hash_token(token),
        )
    ).first()
    return row is not None and row.stamp == _stamp(db, tenant_id, row.party_id)


def redeem(db: Session, *, tenant_id: UUID, token: str) -> tuple[UUID, str] | None:
    """Use the link up and say (whose, what for), or None if it does not work:
    used, replaced, out of date, or made before a password change. One
    conditional update, so two clicks at once give one success."""
    row = db.scalars(
        select(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.token_hash == hash_token(token),
        )
        .execution_options(populate_existing=True)
    ).first()
    if row is None or row.stamp != _stamp(db, tenant_id, row.party_id):
        return None
    now = datetime.now(UTC)
    spent = db.execute(
        update(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.id == row.id,
            OneTimeLink.used_at.is_(None),
            OneTimeLink.superseded_at.is_(None),
            OneTimeLink.expires_at > now,
        )
        .values(used_at=now)
        .returning(OneTimeLink.id)
        .execution_options(synchronize_session=False)
    ).first()
    if spent is None:
        return None
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id="kernel.one_time_links",
        action="one_time_link.used",
        entity_type="one_time_link",
        entity_id=str(row.id),
        details={"party_id": str(row.party_id), "purpose": row.purpose},
    )
    return row.party_id, row.purpose


__all__ = [
    "INVITATION",
    "INVITATION_HOURS",
    "PASSWORD_RESET",
    "RESET_MINUTES",
    "issue",
    "lifetime",
    "redeem",
    "still_fits",
]
