"""The addresses a person confirmed themselves, by a code sent there
(`dotmac_kernel.address_confirmation`)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels
from dotmac_kernel.address_confirmation import (
    AddressBook,
    Numbers,
    bind_address_book,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_party import directory, openers, settings, sign_in_address
from dotmac_party.models import PartyContactPoint


def _numbers(db: Session, tenant_id: UUID) -> Numbers:
    def said(spec: object) -> int:
        return int(resolve(db, spec, tenant_id=tenant_id))  # type: ignore[arg-type]

    return Numbers(
        code_minutes=said(settings.CODE_MINUTES),
        code_tries=said(settings.CODE_TRIES),
        per_person=said(settings.CODES_PER_PERSON),
        per_address=said(settings.CODES_PER_ADDRESS),
        phone_channel=_phone_channel(db, tenant_id),
    )


def confirmed_addresses(
    db: Session, tenant_id: UUID, party_id: UUID, channel: str = "email"
) -> list[tuple[str, datetime]]:
    """What this person confirmed themselves and nobody changed since, the one
    confirmed longest ago first: a link with a code goes to that, never to the
    newest, which a stolen session could have just added."""
    rows = db.execute(
        sa.select(PartyContactPoint.normalized_value, PartyContactPoint.verified_at)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_source == directory.BY_CUSTOMER,
            PartyContactPoint.verified_at.is_not(None),
        )
        .order_by(PartyContactPoint.verified_at, PartyContactPoint.id)
    )
    return [(value, at) for value, at in rows]


def addresses_by_employer(
    db: Session, tenant_id: UUID, party_id: UUID, *, ended: bool = False
) -> list[tuple[str, datetime]]:
    """The work e-mails an employer recorded for this person, newest first.
    ``ended``: the ones no longer in use too."""
    where = [
        PartyContactPoint.tenant_id == tenant_id,
        PartyContactPoint.party_id == party_id,
        PartyContactPoint.channel_type == "email",
        PartyContactPoint.verification_source == directory.BY_EMPLOYER,
        PartyContactPoint.verified_at.is_not(None),
    ]
    if not ended:
        where.append(PartyContactPoint.is_active.is_(True))
    rows = db.execute(
        sa.select(PartyContactPoint.normalized_value, PartyContactPoint.verified_at)
        .where(*where)
        .order_by(PartyContactPoint.verified_at.desc(), PartyContactPoint.id)
    )
    return [(value, at) for value, at in rows]


def held_by_another_since(
    db: Session, tenant_id: UUID, party_id: UUID, address: str
) -> bool:
    """Somebody else was given this e-mail, or confirmed it, after them."""
    rows = db.execute(
        sa.select(PartyContactPoint.party_id, PartyContactPoint.verified_at).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type == "email",
            PartyContactPoint.normalized_value == address,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_source.in_(
                (directory.BY_CUSTOMER, directory.BY_EMPLOYER)
            ),
            PartyContactPoint.verified_at.is_not(None),
        )
    ).all()
    mine = [at for who, at in rows if who == party_id]
    return any(who != party_id and (not mine or at > max(mine)) for who, at in rows)


def _signin(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """Where a sign-in may go: what they confirmed, the oldest first; then what
    a colleague verified, the main one first. Never an employer's word."""
    by_staff = db.scalars(
        sa.select(PartyContactPoint.normalized_value)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == "email",
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_status == "verified",
            PartyContactPoint.verification_source == directory.BY_STAFF,
        )
        .order_by(PartyContactPoint.is_primary.desc(), PartyContactPoint.verified_at)
    )
    own = [value for value, _ in confirmed_addresses(db, tenant_id, party_id)]
    return list(dict.fromkeys([*own, *by_staff]))


def _own_emails(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    return [value for value, _ in confirmed_addresses(db, tenant_id, party_id)]


def _with_address(db: Session, tenant_id: UUID, address: str) -> list[UUID]:
    """Every person who has it, whatever was said of it; a merged one leads to
    the one that stays."""
    held = db.scalars(
        sa.select(PartyContactPoint.party_id).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type == "email",
            PartyContactPoint.normalized_value
            == directory.normalised("email", address),
            PartyContactPoint.is_active.is_(True),
        )
    ).all()
    known = db.scalars(
        sa.select(Party.id).where(
            Party.tenant_id == tenant_id, sa.func.lower(Party.email) == address
        )
    ).all()
    found = dict.fromkeys(
        directory.merged_into(db, tenant_id, one) for one in (*held, *known)
    )
    people = set(
        db.scalars(
            sa.select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id.in_(found),
                Party.party_type == PartyType.person,
            )
        )
    )
    return [one for one in found if one in people]


def _phone_channel(db: Session, tenant_id: UUID) -> str:
    """The setting, where it names a channel that writes to phone numbers."""
    said = str(resolve(db, settings.CODE_PHONE_CHANNEL, tenant_id=tenant_id))
    known = channels.find(said)
    return said if known and known.address == channels.PHONE else "sms"


def _held(
    db: Session, tenant_id: UUID, party_id: UUID, code: str
) -> list[channels.Held]:
    """This person's addresses on a channel, with what they agreed to. A work
    mailbox the employer noted is the employer's say: it never counts as proved,
    and comes after their own addresses unless it was made their main one."""
    kinds = (code, "phone") if code == "sms" else (code,)
    rows = db.execute(
        sa.select(
            PartyContactPoint.normalized_value,
            PartyContactPoint.verification_status,
            PartyContactPoint.verification_source,
            PartyContactPoint.is_primary,
            PartyContactPoint.source,
        )
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type.in_(kinds),
            PartyContactPoint.is_active.is_(True),
            # only claimed for them: nothing is written there
            PartyContactPoint.verification_status != directory.CLAIMED,
        )
        .order_by(PartyContactPoint.is_primary.desc(), PartyContactPoint.id)
    )
    # one number held for two channels is one address (a main row comes first)
    seen: set[str] = set()
    return [
        channels.Held(
            value,
            proved=status == "verified" and source != directory.BY_EMPLOYER,
            agreed=directory.agreed_to_marketing(db, tenant_id, code, value),
            main=main,
            noted=written == directory.BY_STAFF,
            by_person=status == "verified" and source == directory.BY_CUSTOMER,
        )
        for value, status, source, main, written in sorted(
            rows,
            key=lambda row: row[2] == directory.BY_EMPLOYER and not row[3],
        )
        if not (value in seen or seen.add(value))
    ]


def _confirmed(
    db: Session, tenant_id: UUID, party_id: UUID, channel: str, address: str
) -> None:
    directory.record_own_confirmation(
        db,
        scope=TenantScope(tenant_id),
        party_id=party_id,
        channel=channel,
        value=address,
    )


def _own_held(db: Session, tenant_id: UUID, party_id: UUID) -> list[tuple[str, str]]:
    rows = db.execute(
        sa.select(PartyContactPoint.id, PartyContactPoint.normalized_value)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_source == directory.BY_CUSTOMER,
        )
        .order_by(PartyContactPoint.verified_at, PartyContactPoint.id)
    )
    return [(str(point), value) for point, value in rows]


def _stop(db: Session, tenant_id: UUID, party_id: UUID, which: str) -> bool:
    return directory.stop_own_confirmation(
        db, scope=TenantScope(tenant_id), party_id=party_id, point_id=which
    )


bind_address_book(
    AddressBook(
        numbers=_numbers,
        confirmed=_confirmed,
        held=_own_held,
        stop=_stop,
        signin=_signin,
        own=_own_emails,
        ask=sign_in_address.ask,
        waiting=sign_in_address.waiting,
        take_back=sign_in_address.take_back_asked,
        stays=directory.merged_into,
        with_address=_with_address,
        visible=openers.visible_parties,
        sees_all=openers.SEE_ALL,
    )
)
channels.install_person_addresses(_held)

__all__ = [
    "addresses_by_employer",
    "confirmed_addresses",
    "held_by_another_since",
]
