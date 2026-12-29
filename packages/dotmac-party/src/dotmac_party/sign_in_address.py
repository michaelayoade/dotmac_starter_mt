"""A portal opens only at an address its person confirmed themselves.

Where staff press something that would mail a password link to another address
(a changed sign-in address, an invitation), the address is asked first: "is this
you?", by a link with a code (`dotmac_kernel.access_links`). Until the answer is
yes nothing changes, an existing sign-in least of all; at the yes the address is
recorded as theirs and the sign-in is made or moved. The address is one already
kept on the person's contact details: a press stores no contact data.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    links_of,
    live_reference,
    make_link,
    take_back,
)
from dotmac_kernel.address_confirmation import AddressRefused
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.models import AccessLink, Party, PortalAccess
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.portal_switch import portal_open
from dotmac_kernel.portal_web import PREFIXES
from dotmac_kernel.record_actions import give_if_shown
from dotmac_kernel.security import hash_token
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, RESELLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_party import directory
from dotmac_party.models import PartyContactPoint

_NOT_KEPT: Final = (
    "Record the address on their contact details first; they are then asked to "
    "confirm it"
)
_TAKEN: Final = "Somebody else signs in with this address"
_ELSEWHERE: Final = (
    "They already sign in with another address: change it on Portal sign-ins"
)
_NOT_NOW: Final = "The question could not be sent to that address"
#: Why an answer changes nothing any more, as the person who gives it reads it.
_OVER: Final = T(
    "party.sign_in.over",
    "This question no longer holds. Nothing was changed. Ask us for a new one if"
    " you want to sign in.",
)
_NOT_YOURS: Final = T(
    "party.sign_in.address_gone",
    "This question no longer holds: the address is not on your contact details any"
    " more. Nothing was changed.",
)
_USED: Final = T(
    "party.sign_in.address_used",
    "This question no longer holds: another sign-in uses this address now. Nothing"
    " was changed.",
)
_CHANGED: Final = T(
    "party.sign_in.changed_since",
    "This question no longer holds: your sign-in was changed or withdrawn after we"
    " asked. Nothing was changed by your answer.",
)
_LATER: Final = T(
    "party.sign_in.later",
    "This can't be done now. Nothing was changed: try again later, or ask us.",
)
_SHUT: Final = T(
    "party.sign_in.shut",
    "This portal is not open now. Nothing was changed.",
)
_PORTALS: Final = {
    CUSTOMER: "customer",
    RESELLER: "reseller",
    INSTALLER: "supplier",
}


def _point(db: Session, tenant_id: UUID, point_id: UUID) -> PartyContactPoint | None:
    point = db.get(PartyContactPoint, point_id)
    if (
        point is None
        or point.tenant_id != tenant_id
        or point.channel_type != "email"
        or not point.is_active
        or point.verification_status == directory.CLAIMED
    ):
        return None
    return point


def _address_of(db: Session, tenant_id: UUID, point_id: UUID) -> HeldAddress | None:
    point = _point(db, tenant_id, point_id)
    if point is None:
        return None
    since = point.value_changed_at or point.created_at
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return HeldAddress(point.normalized_value, since)


def _name(db: Session, tenant_id: UUID, point_id: UUID) -> str:
    point = _point(db, tenant_id, point_id)
    if point is None:
        return ""
    party = db.get(Party, point.party_id)
    return "" if party is None else str(party.display_name)


def _shown(db: Session, tenant_id: UUID, point_id: UUID) -> Mapping[str, object] | None:
    point = _point(db, tenant_id, point_id)
    name = _name(db, tenant_id, point_id)
    if point is None or not name:
        return None
    return {"party_id": name, "display_value": point.display_value}


def _numbers(db: Session, tenant_id: UUID, audience: str, point_id: UUID) -> list[str]:
    point = _point(db, tenant_id, point_id)
    if point is None:
        return []
    party_id = portal_auth.who_stays(db, tenant_id, point.party_id)
    return portal_auth.numbers_of(db, tenant_id, audience, party_id)


_OR_BY_PHONE: Final = ", or the reference we gave you by phone"
#: (what the page asks, what the setting is named). A supplier has no number of
#: their own and ours run in one series, so only the press's reference counts.
_NUMBER: Final = {
    CUSTOMER: (
        "Your customer number (it is on every invoice)" + _OR_BY_PHONE,
        "customer number",
    ),
    RESELLER: ("Your reseller number" + _OR_BY_PHONE, "reseller number"),
    INSTALLER: ("The reference we gave you by phone", "reference given by phone"),
}
_REFERENCE: Final = "Reference: give it to them by phone, never by e-mail"


def _access(
    db: Session, tenant_id: UUID, audience: str, party_id: UUID
) -> PortalAccess | None:
    return db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.party_id == party_id,
        )
    ).first()


def _not_taken(
    db: Session, tenant_id: UUID, audience: str, party_id: UUID, address: str
) -> bool:
    return not db.scalar(
        select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == audience,
            PortalAccess.email == address,
            PortalAccess.party_id != party_id,
        )
        .limit(1)
    )


def _answered(
    db: Session,
    tenant_id: UUID,
    audience: str,
    code: str,
    point_id: UUID,
    said: Mapping[str, str],
) -> LinkDone:
    point = _point(db, tenant_id, point_id)
    made = links_of(db, tenant_id=tenant_id, purpose=code, record_id=point_id)
    if point is None:
        raise LinkRefused(_NOT_YOURS)
    if not made or made[0].made_by is None:
        raise LinkRefused(_OVER)
    if said.get("answer") != "yes":
        end_links(db, tenant_id=tenant_id, purpose=code, record_id=point_id)
        return LinkDone(T("party.sign_in.no", "Nothing was changed. Thank you."))
    party_id = portal_auth.who_stays(db, tenant_id, point.party_id)
    address = normalize_email(point.normalized_value)
    access = _access(db, tenant_id, audience, party_id)
    base = app_address(db, tenant_id)
    if not base:
        raise LinkRefused(_LATER)
    if not _not_taken(db, tenant_id, audience, party_id, address):
        raise LinkRefused(_USED)
    # a sign-in moved or withdrawn since the question is not undone by it
    if access is not None and access.updated_at > made[0].created_at:
        raise LinkRefused(_CHANGED)
    directory.record_own_confirmation(
        db,
        scope=TenantScope(tenant_id),
        party_id=party_id,
        channel="email",
        value=address,
    )
    url = f"{base}{PREFIXES[audience]}/login"
    held_back = False
    if access is not None and access.email != address:
        moved = portal_auth.give_access(
            db,
            tenant_id=tenant_id,
            audience=audience,
            party_id=party_id,
            email=address,
            move=True,
        )
        # a link to pages that answer "not found" is not mailed
        held_back = not portal_open(db, tenant_id, audience)
        if not held_back:
            portal_auth.send_link(db, moved, sign_in_url=url, invitation=True)
    else:
        try:
            portal_auth.invite(
                db,
                tenant_id=tenant_id,
                audience=audience,
                party_id=party_id,
                address=address,
                sign_in_url=url,
            )
        except portal_auth.InviteRefused as refused:
            words = {"portal_shut": _SHUT, "somebody_else": _USED}
            raise LinkRefused(words.get(refused.code, _OVER)) from None
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=made[0].made_by,
        actor_type="user",
        actor_id=str(made[0].made_by),
        action="party.sign_in.confirmed",
        entity_type="party",
        entity_id=str(party_id),
        occurred_at=datetime.now(UTC),
        details={"audience": audience},
    )
    end_links(db, tenant_id=tenant_id, purpose=code, record_id=point_id)
    if held_back:
        return LinkDone(
            T(
                "party.sign_in.yes_shut",
                "Confirmed. No link was sent: this portal is not open now.",
            )
        )
    return LinkDone(
        T(
            "party.sign_in.yes",
            "Confirmed. We have sent you a link to choose your password.",
        )
    )


def _purpose(name: str, audience: str, right: str) -> LinkPurpose:
    code = f"party.sign_in_{name}"
    portal = _PORTALS[audience]

    def confirmed(
        db: Session, tenant_id: UUID, point_id: UUID, said: Mapping[str, str]
    ) -> LinkDone:
        return _answered(db, tenant_id, audience, code, point_id, said)

    def answers(db: Session, tenant_id: UUID, point_id: UUID) -> list[tuple[str, str]]:
        who = _name(db, tenant_id, point_id)
        return [
            ("yes", f"Yes, this is me. Let me sign in to the {portal} portal as {who}"),
            ("no", "I don't know them. Change nothing"),
        ]

    def number(db: Session, tenant_id: UUID, point_id: UUID) -> list[str]:
        return _numbers(db, tenant_id, audience, point_id)

    words, named = _NUMBER[audience]
    return LinkPurpose(
        fact_of=number,
        fact_words=T(f"{code}.number", words),
        reference_fact=True,
        fact_label=f"Ask for the {named}",
        code=code,
        title=T(f"{code}.title", f"Is this you? Sign in to the {portal} portal"),
        right=right,
        kind="party.contact_point",
        fields=("party_id", "display_value"),
        show=_shown,
        address_of=_address_of,
        act=LinkAct(
            T("party.sign_in.press", "Send my answer"),
            confirmed,
            fields=(
                (
                    "answer",
                    T("party.sign_in.whose", "Whose sign-in this is"),
                    "choice",
                ),
            ),
            choices={"answer": answers},
        ),
        always_open=True,
        address_hours=0,
    )


_MANAGE_USERS: Final = "access_admin.users.manage"
#: Pressed on Portal sign-ins, one for each portal.
_BY_ADMIN: Final = {
    audience: _purpose(audience, audience, _MANAGE_USERS) for audience in _PORTALS
}
#: Pressed on a reseller, by who may let its people in.
MEMBER: Final = _purpose("member", RESELLER, "reseller_management.member.sign_in")
#: Pressed on a vendor's person, by who may let them in.
VENDOR: Final = _purpose("vendor", INSTALLER, "procurement.vendor_person.sign_in")
PURPOSES: Final = (*_BY_ADMIN.values(), MEMBER, VENDOR)
_AUDIENCE_OF: Final = {
    **{purpose.code: audience for audience, purpose in _BY_ADMIN.items()},
    MEMBER.code: RESELLER,
    VENDOR.code: INSTALLER,
}


def ask(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    audience: str,
    party_id: UUID,
    address: str,
    move: bool = False,
    purpose: LinkPurpose | None = None,
) -> str:
    """Ask the owner of ``address`` whether the sign-in is theirs. Nothing about
    a sign-in changes here. ``move``: the press is the change of address. Gives
    back what the page says."""
    purpose = purpose or _BY_ADMIN.get(audience)
    if purpose is None:
        raise AddressRefused(_NOT_NOW)
    party_id = portal_auth.who_stays(db, tenant_id, party_id)
    address = normalize_email(address)
    access = _access(db, tenant_id, audience, party_id)
    if access is not None and access.email != address and not move:
        raise AddressRefused(_ELSEWHERE)
    if not _not_taken(db, tenant_id, audience, party_id, address):
        raise AddressRefused(_TAKEN)
    point_id = db.scalar(
        select(PartyContactPoint.id)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == "email",
            PartyContactPoint.normalized_value
            == directory.normalised("email", address),
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_status != directory.CLAIMED,
        )
        .limit(1)
    )
    if point_id is None:
        raise AddressRefused(_NOT_KEPT)
    base = app_address(db, tenant_id)
    if not base:
        raise AddressRefused(ADDRESS_NOT_SET.default)
    end_links(db, tenant_id=tenant_id, purpose=purpose.code, record_id=point_id)
    try:
        path = make_link(
            db, tenant_id=tenant_id, purpose=purpose.code, record_id=point_id, by=actor
        )
    except LinkError as not_made:
        raise AddressRefused(str(not_made)) from None
    subject = purpose.title.default
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=f"sign-in-address:{hash_token(path)[:32]}",
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=address,
        subject=subject,
        # the link's own value is sealed until it is sent
        text=f"{subject}\n\n{base}{{secret}}\n",
        secret=path,
        secret_until=datetime.now(UTC) + timedelta(days=purpose.days),
        template_provenance="party:sign_in_address",
    )
    give_if_shown(
        "sign_in_address",
        _REFERENCE,
        live_reference(
            db, tenant_id=tenant_id, purpose=purpose.code, record_id=point_id
        ),
    )
    waits = "their sign-in stays as it is" if access else "no sign-in is made"
    return (
        f"Asked at {address}: until they confirm it, {waits}. The answer also"
        " asks something the mail doesn't show."
    )


def take_back_asked(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    party_id: UUID,
    audience: str,
    purposes: tuple[LinkPurpose, ...] = (),
) -> int:
    """The unanswered questions to this person for this portal end: the link
    then answers like an unknown one. The caller has asked the right."""
    codes = [p.code for p in purposes] or [
        code for code, who in _AUDIENCE_OF.items() if who == audience
    ]
    found = db.scalars(
        select(AccessLink.id)
        .join(
            PartyContactPoint,
            (PartyContactPoint.tenant_id == AccessLink.tenant_id)
            & (PartyContactPoint.id == AccessLink.record_id),
        )
        .where(
            AccessLink.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            AccessLink.purpose.in_(codes),
            AccessLink.ended_at.is_(None),
            AccessLink.ends_at > datetime.now(UTC),
        )
    ).all()
    return sum(
        take_back(db, tenant_id=tenant_id, link_id=link_id, by=actor, asked=True)
        for link_id in found
    )


def waiting(db: Session, tenant_id: UUID) -> dict[tuple[UUID, str], str]:
    """``(person, portal) -> address`` asked and not yet answered."""
    rows = db.execute(
        select(
            PartyContactPoint.party_id,
            AccessLink.purpose,
            PartyContactPoint.normalized_value,
        )
        .join(
            AccessLink,
            (AccessLink.tenant_id == PartyContactPoint.tenant_id)
            & (AccessLink.record_id == PartyContactPoint.id),
        )
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            AccessLink.purpose.in_(list(_AUDIENCE_OF)),
            AccessLink.ended_at.is_(None),
            AccessLink.ends_at > datetime.now(UTC),
        )
    )
    return {(party, _AUDIENCE_OF[code]): address for party, code, address in rows}


__all__ = ["MEMBER", "PURPOSES", "VENDOR", "ask", "take_back_asked", "waiting"]
