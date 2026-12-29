"""Telling a person that their sign-in was touched, and remembering the addresses
that stopped being theirs.

A second sign-in step set up, replaced or taken off is told at every address
known, and at those removed or changed lately. No message here holds a link.
An address that stopped is kept sealed, in sign-in's tickets; a sign-in address
that changed also stops codes to the new one for a while (`changed_lately`).

Nothing here commits.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel import channels
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.models import Party, PortalAccess, SecondStepTicket, Tenant
from dotmac_kernel.person_sealed import (
    PersonSecretError,
    open_person_secret,
    seal_person_secret,
)
from dotmac_kernel.security import hash_token
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve

logger = logging.getLogger(__name__)

#: The ticket kind of a kept address. A reset of the second step leaves these.
OLD_ADDRESS: Final = "old_address"
#: A sign-in address that changed stays on record: what was proved before it
#: proves nothing about the new one.
_KEPT: Final = timedelta(days=3650)


def _bound(tenant_id: UUID, party_id: UUID) -> dict:
    """As sign-in's tickets are sealed, so that a change of the app key moves
    these rows with the others (`second_factor`'s sealed store)."""
    return {
        "purpose": "second_factor.totp",
        "plane": "tenant",
        "subject_id": party_id,
        "organisation_id": tenant_id,
    }


def _number(key: str, default: int, least: int, most: int, label: str) -> SettingSpec:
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


SETTLE_HOURS = _number(
    "second_step_address_settle_hours",
    24,
    1,
    720,
    "No sign-in code to a changed address for (hours)",
)
NOTICE_DAYS = _number(
    "account_old_address_notice_days",
    7,
    0,
    31,
    "Tell a removed address about the account for (days)",
)
HELP_CONTACT: SettingSpec[str] = SettingSpec(
    domain=SettingDomain.auth,
    key="account_help_contact",
    value_type=SettingValueType.string,
    default="",
    label="Whom to ask about a sign-in message (empty: your administrator)",
    description="Whom to ask about a sign-in message (empty: your administrator)",
)
register_specs([SETTLE_HOURS, NOTICE_DAYS, HELP_CONTACT])


def help_contact(db: Session, tenant_id: UUID) -> str:
    said = str(resolve(db, HELP_CONTACT, tenant_id=tenant_id) or "").strip()
    if said:
        return said
    name = db.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
    return f"your administrator at {name}" if name else "your administrator"


def address_gone(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    channel: str,
    old: str,
    signs_in: bool = False,
) -> None:
    """``old`` was removed or changed. ``signs_in``: it was one they sign in
    with; that is recorded even where the address itself can't be sealed. For
    any other address a failure is logged and the change goes on."""
    if not old:
        return
    try:
        sealed = seal_person_secret(
            json.dumps([channel, old]), **_bound(tenant_id, party_id)
        )
    except PersonSecretError:
        logger.error("an old address could not be kept")
        if not signs_in:
            return
        sealed = None
    now = datetime.now(UTC)
    row = SecondStepTicket(
        id=uuid4(),
        tenant_id=tenant_id,
        party_id=party_id,
        kind=OLD_ADDRESS,
        token_hash=hash_token(f"old-address:{uuid4()}"),
        stamp="sign_in" if signs_in else "",
        expires_at=now + _KEPT,
        used_at=now,
        sealed_value=sealed,
    )
    db.add(row)
    db.flush()


def _gone(db: Session, tenant_id: UUID, party_id: UUID) -> list[SecondStepTicket]:
    return list(
        db.scalars(
            select(SecondStepTicket).where(
                SecondStepTicket.tenant_id == tenant_id,
                SecondStepTicket.party_id == party_id,
                SecondStepTicket.kind == OLD_ADDRESS,
            )
        )
    )


def forget(db: Session, tenant_id: UUID, now: datetime) -> int:
    """A stopped address is dropped once nobody is told there any more; when it
    stopped stays. Run by the daily clean-up job."""
    days = resolve(db, NOTICE_DAYS, tenant_id=tenant_id)
    rows = db.scalars(
        select(SecondStepTicket).where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.kind == OLD_ADDRESS,
            SecondStepTicket.sealed_value.is_not(None),
            SecondStepTicket.used_at <= now - timedelta(days=days),
        )
    ).all()
    for row in rows:
        row.sealed_value = None
    db.flush()
    return len(rows)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def sign_in_changed_at(db: Session, tenant_id: UUID, party_id: UUID) -> datetime | None:
    """When an address this person signs in with last changed."""
    times = [
        _aware(row.used_at)
        for row in _gone(db, tenant_id, party_id)
        if row.stamp == "sign_in" and row.used_at is not None
    ]
    return max(times, default=None)


def changed_lately(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    at = sign_in_changed_at(db, tenant_id, party_id)
    if at is None:
        return False
    hours = resolve(db, SETTLE_HOURS, tenant_id=tenant_id)
    return datetime.now(UTC) - at < timedelta(hours=hours)


def mail_on(db: Session, tenant_id: UUID) -> bool:
    """A mail connection is on. An app with nothing that sets connections up
    sends e-mail its own way."""
    if not channels.connections_known():
        return True
    return any(
        item.channel.address == channels.EMAIL
        for item in channels.offered(db, tenant_id, "code")
    )


def _phone_channel(db: Session, tenant_id: UUID) -> str:
    if not channels.connections_known():
        return ""
    return next(
        (
            item.channel.code
            for item in channels.offered(db, tenant_id, "code")
            if item.channel.address == channels.PHONE
        ),
        "",
    )


def _known(db: Session, tenant_id: UUID, party_id: UUID) -> list[tuple[str, str]]:
    """``(channel, address)``: every one known for this person, and those that
    stopped within the last days."""
    found: list[tuple[str, str]] = []
    party = db.get(Party, party_id)
    if party is not None and party.tenant_id == tenant_id and party.email:
        found.append(("email", party.email))
    found += [
        ("email", address)
        for address in db.scalars(
            select(PortalAccess.email).where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.party_id == party_id,
                PortalAccess.is_active.is_(True),
            )
        )
    ]
    phone = _phone_channel(db, tenant_id)
    for code in ("email", "sms"):
        found += [
            (code, held.value)
            for held in channels.person_addresses(db, tenant_id, party_id, code)
        ]
    days = resolve(db, NOTICE_DAYS, tenant_id=tenant_id)
    since = datetime.now(UTC) - timedelta(days=days)
    for row in _gone(db, tenant_id, party_id):
        if row.sealed_value is None or _aware(row.used_at or since) <= since:
            continue
        try:
            said = open_person_secret(row.sealed_value, **_bound(tenant_id, party_id))
        except PersonSecretError:
            logger.error("a kept address can't be opened")
            continue
        channel, address = json.loads(said)
        found.append((channel, address))
    once: dict[str, tuple[str, str]] = {}
    for channel, address in found:
        if channel == "email":
            once.setdefault(address.casefold(), ("email", address))
        elif phone:
            once.setdefault(address, (phone, address))
    return list(once.values())


_STEP_WORDS: Final = {
    "set_up": "A second sign-in step was set up for your account",
    "replaced": "The second sign-in step of your account was changed",
    "taken_off": "The second sign-in step of your account was taken off",
    "address": "The address you sign in with was changed",
    "linked": "A sign-in at another provider was linked to your account",
    "unlinked": "A sign-in at another provider was removed from your account",
    "password": "The password of your account was changed",
}


def tell(db: Session, tenant_id: UUID, party_id: UUID, what: str) -> None:
    """Tell the person what happened to their sign-in, when, and whom to ask.
    A message that can't be queued never undoes what happened; it is logged."""
    subject = _STEP_WORDS[what]
    try:
        with db.begin_nested():
            when = datetime.now(UTC)
            text = (
                f"{subject} on {when:%d %B %Y at %H:%M} UTC.\n"
                f"If this was not you, contact {help_contact(db, tenant_id)} at once.\n"
            )
            event = uuid4()
            for channel, address in _known(db, tenant_id, party_id):
                create_dispatch(
                    db,
                    tenant_id,
                    idempotency_key=(
                        f"account-notice:{event}:{hash_token(address)[:16]}"
                    ),
                    on_conflict="return_existing",
                    channel=channel,
                    category="account.access",
                    address=address,
                    subject=subject if channel == "email" else None,
                    text=text,
                    template_provenance="kernel:account_notice",
                )
    except Exception as error:
        logger.error("account notice not queued: %s", type(error).__name__)


__all__ = [
    "HELP_CONTACT",
    "NOTICE_DAYS",
    "OLD_ADDRESS",
    "SETTLE_HOURS",
    "address_gone",
    "changed_lately",
    "help_contact",
    "mail_on",
    "sign_in_changed_at",
    "tell",
]
