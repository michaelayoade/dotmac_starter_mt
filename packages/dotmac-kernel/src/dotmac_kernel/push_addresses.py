"""Where a person's signed-in devices take push messages.

An address is no contact: nobody else sees or chooses it. It belongs to one
sign-in, is written only by the signed-in person, is kept sealed, and answers
only while that sign-in works. Signing out, ending the session and leaving all
end it. Messaging asks for it through `channels.person_addresses`."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from dotmac_kernel import settings_crypto
from dotmac_kernel.models import AuthPushAddress, AuthSession
from dotmac_kernel.security import hash_token

_TABLE = "auth_push_addresses"


def _place(tenant_id: UUID, row_id: UUID) -> settings_crypto.SettingPlace:
    return settings_crypto.SettingPlace(tenant_id, "record", row_id, _TABLE, "address")


def _working(tenant_id: UUID, now: datetime) -> tuple:
    return (
        AuthSession.tenant_id == tenant_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
        or_(AuthSession.idle_expires_at.is_(None), AuthSession.idle_expires_at > now),
    )


def register(db: Session, *, session: AuthSession, address: str) -> None:
    """This sign-in's device takes push messages at ``address``. The caller has
    proved the session is the asker's own. A device has one owner: whoever
    signed in on it last."""
    tenant_id, digest = session.tenant_id, hash_token(address)
    working = select(AuthSession.id).where(*_working(tenant_id, datetime.now(UTC)))
    db.execute(
        delete(AuthPushAddress)
        .where(
            AuthPushAddress.tenant_id == tenant_id,
            or_(
                AuthPushAddress.address_hash == digest,
                AuthPushAddress.session_id == session.id,
                # what this person's ended sign-ins left behind
                (AuthPushAddress.party_id == session.party_id)
                & AuthPushAddress.session_id.not_in(working),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    row_id = uuid4()
    db.add(
        AuthPushAddress(
            id=row_id,
            tenant_id=tenant_id,
            party_id=session.party_id,
            session_id=session.id,
            address_hash=digest,
            address_sealed=settings_crypto.encrypt_value(
                address, place=_place(tenant_id, row_id)
            ),
        )
    )
    db.flush()


def forget(db: Session, *, tenant_id: UUID, session_ids: list[UUID]) -> None:
    if session_ids:
        db.execute(
            delete(AuthPushAddress)
            .where(
                AuthPushAddress.tenant_id == tenant_id,
                AuthPushAddress.session_id.in_(session_ids),
            )
            .execution_options(synchronize_session=False)
        )


def addresses(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """The person's devices that are signed in now, the latest first. One that
    no longer opens is left out: the device registers again."""
    rows = db.scalars(
        select(AuthPushAddress)
        .join(AuthSession, AuthSession.id == AuthPushAddress.session_id)
        .where(
            AuthPushAddress.tenant_id == tenant_id,
            AuthPushAddress.party_id == party_id,
            *_working(tenant_id, datetime.now(UTC)),
        )
        .order_by(AuthPushAddress.created_at.desc(), AuthPushAddress.id)
    )
    opened = (
        settings_crypto.decrypt_value(
            row.address_sealed, place=_place(tenant_id, row.id)
        )
        for row in rows
    )
    return [address for address in opened if address]


__all__ = ["addresses", "forget", "register"]
