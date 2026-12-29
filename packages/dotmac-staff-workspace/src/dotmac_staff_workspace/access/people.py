"""What one person may do about another's access, ending a leaver's access on
every road, and API keys.

One rule throughout: nobody gives more than they hold. Acting on somebody's
sign-in (a password link, an enrolment code, a reset) is acting with their
rights, so it needs all of them; a role or a key carries only rights its maker
holds.

Nothing here commits, and a refused code must be answered, not raised, so that
the try is counted.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel import (
    account_notices,
    address_confirmation,
    one_time_links,
    portal_auth,
    portal_second_factor,
    second_factor,
    sessions,
    staff_sign_in,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import partner
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.machine_auth import (
    CONNECTION_KEY_APPLICATION,
    PERSON_KEY_APPLICATION,
    MachineKeyUnavailableError,
    hash_machine_key,
    key_rights,
)
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import (
    OneTimeLink,
    Party,
    PartyRoleGrant,
    PartyType,
    PortalAccess,
    Role,
    SecondStepTicket,
    Tenant,
)
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.person_now import STAFF, person_now
from dotmac_kernel.portal_switch import portal_open
from dotmac_kernel.role_rights import (
    RoleRightsRefusal,
    codes_of_roles,
    require_may_act_on_super,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from dotmac_staff_workspace.signin import account_links

KEY_LONGEST_DAYS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain.auth,
    key="api_key_longest_days",
    value_type=SettingValueType.integer,
    default=365,
    min_value=1,
    max_value=3650,
    label="Longest life of an API key (days)",
    description="Longest life of an API key (days)",
)
KEY_OVERLAP_HOURS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain.auth,
    key="api_key_overlap_hours",
    value_type=SettingValueType.integer,
    default=24,
    min_value=0,
    max_value=168,
    label="Hours an old API key still works after renewal",
    description="Hours an old API key still works after renewal",
)
#: The other app has to be given the new key before the old one stops.
CONNECTION_KEY_OVERLAP_DAYS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain.auth,
    key="connection_key_overlap_days",
    value_type=SettingValueType.integer,
    default=7,
    min_value=0,
    max_value=30,
    label="Days an old connection key still works after renewal",
    description="Days an old connection key still works after renewal",
)
register_specs([KEY_LONGEST_DAYS, KEY_OVERLAP_HOURS, CONNECTION_KEY_OVERLAP_DAYS])

_KEY_APPLICATION = PERSON_KEY_APPLICATION
#: Who may make or renew a key that outlives them.
CONNECTION_KEYS: Final = "access_admin.connection_keys.manage"
#: Gives the applications this one has a connection to: name -> why it can't be
#: chosen for a key, "" where it can.
APPLICATIONS_POINT: Final = "staff_workspace.other_applications"


def other_applications(db: Session, tenant_id: UUID) -> dict[str, str]:
    find = partner(APPLICATIONS_POINT)  # None: no integrator here
    return {} if find is None else dict(find(db, tenant_id))


def _connection_rights(codes: Sequence[str]) -> bool:
    """Whether any of ``codes`` tells callers apart. Refuses a right that no
    composed route lets a key for a connection carry."""
    declared = key_rights()
    if not set(codes) <= declared.keys():
        raise BadRequestError("A key for a connection only reads published lists")
    return any(declared[code].apart for code in codes)


def _tells_apart(codes: Sequence[str]) -> bool:
    """Whether a list read with one of ``codes`` is read by one application."""
    declared = key_rights()
    return any(code in declared and declared[code].apart for code in codes)


def _may_name(db: Session, tenant: Tenant, application: str) -> None:
    said = other_applications(db, tenant.id).get(application)
    if said is None:
        raise ConflictError(f"No connection to {application}")
    if said:
        raise ConflictError(f"{application} can't be chosen: {said}")


# ── Nobody gives more than they hold ────────────────────────────────────────


def role_slugs(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """Also of somebody switched off: what they would hold when back."""
    return list(
        db.scalars(
            select(Role.slug)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.tenant_id == Role.tenant_id)
                & (PartyRoleGrant.role_id == Role.id),
            )
            .where(Role.tenant_id == tenant_id, PartyRoleGrant.party_id == party_id)
        )
    )


def held_codes(db: Session, tenant_id: UUID, party_id: UUID) -> frozenset[str]:
    return codes_of_roles(db, tenant_id, role_slugs(db, tenant_id, party_id))


_FULL_ADMINISTRATOR = frozenset(
    {"access_admin.roles.manage", "access_admin.grants.manage"}
)


def is_full_administrator(held: frozenset[str]) -> bool:
    """The one who manages all roles may give any right that exists, also one
    nobody holds; everybody else only what they hold."""
    return _FULL_ADMINISTRATOR <= held


def _person(db: Session, tenant: Tenant, party_id: UUID) -> Party:
    party = db.scalars(
        select(Party).where(
            Party.tenant_id == tenant.id,
            Party.id == party_id,
            Party.party_type == PartyType.person,
        )
    ).first()
    if party is None:
        raise NotFoundError("User not found")
    return party


def require_may_act_on(
    db: Session, tenant: Tenant, actor: Party, party_id: UUID
) -> None:
    """Nobody touches the access of somebody who holds more than they do."""
    try:
        require_may_act_on_super(db, tenant.id, actor.id, party_id)
    except RoleRightsRefusal as exc:
        raise ConflictError(str(exc)) from exc
    mine = held_codes(db, tenant.id, actor.id)
    if not (is_full_administrator(mine) or held_codes(db, tenant.id, party_id) <= mine):
        raise ConflictError("This person holds rights you do not")


def may_act_on(db: Session, tenant: Tenant, actor: Party, party_id: UUID) -> Party:
    """The person, when `actor` may act on their sign-in. Never oneself."""
    party = _person(db, tenant, party_id)
    if actor.id == party_id:
        raise ConflictError("Somebody else has to do this for your own account")
    require_may_act_on(db, tenant, actor, party_id)
    return party


def _audit(
    db: Session,
    tenant: Tenant,
    actor: Party,
    action: str,
    entity_type: str,
    entity_id: str,
    **details: object,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=dict(details),
    )
    db.flush()


def send_link(
    db: Session,
    tenant: Tenant,
    actor: Party,
    party_id: UUID,
    *,
    purpose: str,
    sign_in_url: str,
) -> None:
    """Invite somebody, or send them a password link."""
    party = may_act_on(db, tenant, actor, party_id)
    if not party.is_active or not party.email:
        raise ConflictError("The person is inactive or has no address")
    account_links.send(
        db,
        tenant_id=tenant.id,
        party_id=party.id,
        address=party.email,
        purpose=purpose,
        sign_in_url=sign_in_url,
        requested_by=actor.id,
    )
    action = (
        "access_admin.user.invite"
        if purpose == one_time_links.INVITATION
        else "access_admin.user.password_link"
    )
    _audit(db, tenant, actor, action, "party", str(party.id))


def enrolment_code(db: Session, tenant: Tenant, actor: Party, party_id: UUID) -> str:
    party = may_act_on(db, tenant, actor, party_id)
    if not party.is_active:
        raise ConflictError("The person is inactive")
    value = second_factor.issue_ticket(
        db,
        tenant_id=tenant.id,
        party_id=party.id,
        kind=second_factor.Ticket.ENROLMENT_CODE,
    )
    _audit(db, tenant, actor, "second_step.code_issued", "party", str(party.id))
    return value


def reset_second_step(
    db: Session, tenant: Tenant, actor: Party, party_id: UUID
) -> None:
    party = may_act_on(db, tenant, actor, party_id)
    second_factor.reset(db, tenant_id=tenant.id, party_id=party.id)
    sessions.end_sessions(
        db, tenant_id=tenant.id, party_id=party.id, reason="second_step_reset"
    )
    _audit(db, tenant, actor, "second_step.reset", "party", str(party.id))


# ── Portals ─────────────────────────────────────────────────────────────────


def take_back_question(
    db: Session, tenant: Tenant, actor: Party, party_id: UUID, audience: str
) -> None:
    book = address_confirmation.book()
    if (
        book is None
        or book.take_back is None
        or not book.take_back(db, tenant.id, actor.id, party_id, audience)
    ):
        raise ConflictError("No question waits for an answer")
    _audit(
        db,
        tenant,
        actor,
        "portal.question_taken_back",
        "party",
        str(party_id),
        audience=audience,
    )


def waiting_addresses(db: Session, tenant: Tenant) -> dict[tuple[UUID, str], str]:
    """``(person, portal) -> address`` asked to be confirmed, unanswered."""
    book = address_confirmation.book()
    if book is None or book.waiting is None:
        return {}
    return book.waiting(db, tenant.id)


def named(
    db: Session, tenant: Tenant, waiting: dict[tuple[UUID, str], str]
) -> list[tuple[UUID, str, str, str]]:
    """``(person, name, portal, address)`` for what waits."""
    names = {
        row.id: row.display_name
        for row in db.scalars(
            select(Party).where(
                Party.tenant_id == tenant.id,
                Party.id.in_([party_id for party_id, _ in waiting]),
            )
        )
    }
    return [
        (party_id, names.get(party_id) or "", audience, address)
        for (party_id, audience), address in sorted(waiting.items(), key=str)
    ]


def portal_accesses(db: Session, tenant: Tenant) -> list[tuple[PortalAccess, Party]]:
    rows = db.execute(
        select(PortalAccess, Party)
        .join(
            Party,
            (Party.tenant_id == PortalAccess.tenant_id)
            & (Party.id == PortalAccess.party_id),
        )
        .where(PortalAccess.tenant_id == tenant.id)
        .order_by(Party.display_name, PortalAccess.audience)
    )
    return [(row[0], row[1]) for row in rows]


class SeveralPeople(ConflictError):
    """More than one person the inviter may see has this address: choose."""

    def __init__(self, choices: Sequence[tuple[UUID, str]]) -> None:
        super().__init__("Choose the person")
        self.choices = tuple(choices)


_INVITE_WORDS = {
    "unconfirmed": "They have not confirmed their address",
    "other_address": "They already sign in with another address: change it on "
    "Portal sign-ins",
    "not_theirs": "That is not a confirmed address of this person",
    "somebody_else": "Somebody else signs in with this address",
    "company": "Choose a contact of this company",
    "person_off": "This person is switched off, or nobody lets them in",
    "portal_shut": "That portal is shut: open it on its settings page first",
}


def _person_with(
    db: Session,
    tenant: Tenant,
    actor: Party,
    address: str,
    chosen: UUID | None,
) -> UUID:
    """The one person the typed address leads to, or the one chosen among them.
    Nobody is ever made here."""
    book = address_confirmation.book()
    if book is None or book.with_address is None or book.visible is None:
        found = list(
            db.scalars(
                select(Party.id).where(
                    Party.tenant_id == tenant.id,
                    Party.party_type == PartyType.person,
                    func.lower(Party.email) == address,
                )
            )
        )
        seen = set(found)
    else:
        found = book.with_address(db, tenant.id, address)

        def may(code: str) -> bool:
            return authorize_party(db, tenant=tenant, party=actor, code=code)

        # who sees every person sees everybody with this address too
        seen = (
            set(found)
            if book.sees_all and may(book.sees_all)
            else book.visible(db, tenant.id, may)
        )
    if not found:
        raise NotFoundError("Open the customer or contact first")
    visible = [one for one in found if one in seen]
    if not visible:
        raise ConflictError("Somebody you may not see has this address")
    if chosen is not None:
        if chosen not in visible:
            raise NotFoundError("Open the customer or contact first")
        return chosen
    if len(visible) > 1:
        names = {
            row.id: row.display_name
            for row in db.scalars(
                select(Party).where(Party.tenant_id == tenant.id, Party.id.in_(visible))
            )
        }
        raise SeveralPeople([(one, names.get(one) or str(one)) for one in visible])
    return visible[0]


def _ask_owner(
    db: Session,
    tenant: Tenant,
    actor: Party,
    audience: str,
    party_id: UUID,
    address: str,
    move: bool = False,
) -> str:
    """Where the address isn't confirmed by its owner: ask them; nothing about a
    sign-in changes before their yes."""
    book = address_confirmation.book()
    if book is None or book.ask is None:
        raise ConflictError("They have not confirmed their address")
    try:
        return book.ask(db, tenant.id, actor.id, audience, party_id, address, move)
    except address_confirmation.AddressRefused as refused:
        raise ConflictError(str(refused)) from None


def invite_to_portal(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    audience: str,
    email: str,
    sign_in_url: str,
    party_id: UUID | None = None,
) -> str:
    """Portal access for a person already here and their link. It gives no staff
    right, so no more is needed than managing users. Answers what to say."""
    address = normalize_email(email)
    if not address:
        raise BadRequestError("An address is needed")
    signed = db.scalar(
        select(PortalAccess.party_id).where(
            PortalAccess.tenant_id == tenant.id,
            PortalAccess.audience == audience,
            PortalAccess.email == address,
        )
    )
    person = (
        signed
        if signed and party_id is None
        else _person_with(db, tenant, actor, address, party_id)
    )
    try:
        done = portal_auth.invite(
            db,
            tenant_id=tenant.id,
            audience=audience,
            party_id=person,
            address=address,
            sign_in_url=sign_in_url,
        )
    except portal_auth.InviteRefused as refused:
        if refused.code in ("unconfirmed", "not_theirs"):
            said = _ask_owner(
                db, tenant, actor, audience, person, refused.address or address
            )
            _audit(
                db,
                tenant,
                actor,
                "portal.address_asked",
                "party",
                str(person),
                audience=audience,
            )
            return said
        raise ConflictError(
            "Choose one of: " + ", ".join(refused.choices)
            if refused.code == "choose"
            else _INVITE_WORDS[refused.code]
        ) from None
    _audit(
        db,
        tenant,
        actor,
        "portal.invited",
        "party",
        str(done.party_id),
        audience=audience,
    )
    if done.kept:
        return "Link queued. They keep signing in with the address they have."
    return "Message queued."


def second_people(db: Session, tenant: Tenant) -> set[UUID]:
    """The sign-ins of people made a second time by an earlier invitation: they
    are on no record, and another person has their address. Marked for somebody
    to look at; nothing is changed."""
    book = address_confirmation.book()
    if book is None or book.with_address is None or book.visible is None:
        return set()
    on_a_record = book.visible(db, tenant.id, lambda code: True)
    return {
        access.id
        for access, party in portal_accesses(db, tenant)
        if party.id not in on_a_record
        and any(
            one != party.id for one in book.with_address(db, tenant.id, access.email)
        )
    }


def _portal_access(db: Session, tenant: Tenant, access_id: UUID) -> PortalAccess:
    access = db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant.id, PortalAccess.id == access_id
        )
    ).first()
    if access is None:
        raise NotFoundError("Access not found")
    return access


def change_portal_address(
    db: Session,
    tenant: Tenant,
    actor: Party,
    access_id: UUID,
    *,
    email: str,
    sign_in_url: str,
) -> bool:
    """The one change of a portal sign-in's address. An address its owner
    confirmed gets the link, nothing works until a password is chosen there, and
    the old one is told. Any other is asked first and the sign-in stays as it is
    until they confirm. True: the address is changed and no link was mailed,
    the portal being shut."""
    access = _portal_access(db, tenant, access_id)
    if access.party_id == actor.id:
        raise ConflictError("Somebody else has to do this for your own account")
    address = normalize_email(email)
    old = access.email
    if not address or address == old:
        raise BadRequestError("Give the new address")
    if db.scalar(
        select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == tenant.id,
            PortalAccess.audience == access.audience,
            PortalAccess.email == address,
        )
        .limit(1)
    ):
        raise ConflictError("Somebody else signs in with that address")
    if address not in portal_auth.signin_choices(db, tenant.id, access.party_id):
        _ask_owner(
            db,
            tenant,
            actor,
            access.audience,
            access.party_id,
            address,
            move=True,
        )
        _audit(
            db,
            tenant,
            actor,
            "portal.address_change_asked",
            "party",
            str(access.party_id),
            audience=access.audience,
            old=old,
            new=address,
        )
        return False
    moved = portal_auth.give_access(
        db,
        tenant_id=tenant.id,
        audience=access.audience,
        party_id=access.party_id,
        email=address,
        move=True,
    )
    # a link to pages that answer "not found" is not mailed
    held_back = not portal_open(db, tenant.id, access.audience)
    if not held_back:
        portal_auth.send_link(db, moved, sign_in_url=sign_in_url, invitation=True)
    _audit(
        db,
        tenant,
        actor,
        "portal.address_changed",
        "party",
        str(access.party_id),
        audience=access.audience,
        old=old,
        new=address,
    )
    return held_back


def portal_enrolment_code(
    db: Session, tenant: Tenant, actor: Party, access_id: UUID
) -> str:
    access = _portal_access(db, tenant, access_id)
    if not access.is_active or access.party_id == actor.id:
        raise ConflictError("Not for this access")
    value = portal_second_factor.issue_code(db, access)
    _audit(
        db,
        tenant,
        actor,
        "second_step.code_issued",
        "party",
        str(access.party_id),
        audience=access.audience,
    )
    return value


def reset_portal_second_step(
    db: Session, tenant: Tenant, actor: Party, access_id: UUID
) -> None:
    access = _portal_access(db, tenant, access_id)
    if access.party_id == actor.id:
        raise ConflictError("Somebody else has to do this for your own account")
    portal_second_factor.reset(db, access)
    portal_auth.end_sessions(db, access)
    _audit(
        db,
        tenant,
        actor,
        "second_step.reset",
        "party",
        str(access.party_id),
        audience=access.audience,
    )


def withdraw_portal_access(
    db: Session, tenant: Tenant, actor: Party, access_id: UUID
) -> None:
    access = _portal_access(db, tenant, access_id)
    portal_auth.withdraw_access(db, access)
    _audit(
        db,
        tenant,
        actor,
        "portal.withdrawn",
        "party",
        str(access.party_id),
        audience=access.audience,
    )


# ── Leaving ─────────────────────────────────────────────────────────────────


def end_access(db: Session, *, tenant_id: UUID, party_id: UUID) -> None:
    """Every staff road that is not a session or a role: remembered devices,
    pending sign-ins and enrolment codes, unused links, links to an outside
    provider, and API keys the person
    made (they have seen those secrets) except those for a connection between two
    apps, which serve the connection and are ended on the keys page. Their
    records and history stay, and so
    does their portal: a leaver who is a customer stays one."""
    now = datetime.now(UTC)
    second_factor.end_devices(db, tenant_id=tenant_id, party_id=party_id)
    db.execute(
        delete(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant_id,
            SecondStepTicket.party_id == party_id,
            # the addresses that stopped are still told, and still count as new
            SecondStepTicket.kind != account_notices.OLD_ADDRESS,
        )
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == tenant_id,
            OneTimeLink.party_id == party_id,
            OneTimeLink.used_at.is_(None),
            OneTimeLink.superseded_at.is_(None),
        )
        .values(superseded_at=now)
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(MachineCredential)
        .where(
            MachineCredential.tenant_id == tenant_id,
            MachineCredential.made_by_party_id == party_id,
            MachineCredential.revoked_at.is_(None),
            MachineCredential.source_application.is_distinct_from(
                CONNECTION_KEY_APPLICATION
            ),
        )
        .values(revoked_at=now, is_active=False)
        .execution_options(synchronize_session=False)
    )
    # coming back means linking again
    staff_sign_in.close_links(db, tenant_id, party_id)


# ── API keys ────────────────────────────────────────────────────────────────


def grantable_codes(db: Session, tenant: Tenant, actor: Party) -> list[str]:
    """What the actor may put into a key: their own rights, never a sensitive
    one, because a key passes no second step."""
    catalogue = active_permissions()
    return sorted(
        code
        for code in held_codes(db, tenant.id, actor.id)
        # A stored right no module of this app declares is in no key.
        if (spec := catalogue.spec(code)) is not None and not spec.sensitive
    )


def _may_make_connection_keys(db: Session, tenant: Tenant, actor: Party) -> None:
    if CONNECTION_KEYS not in held_codes(db, tenant.id, actor.id):
        raise ConflictError("You may not make a key that outlives you")


def list_keys(db: Session, tenant: Tenant) -> list[tuple[MachineCredential, str]]:
    rows = db.execute(
        select(MachineCredential, Party.display_name)
        .outerjoin(
            Party,
            (Party.tenant_id == MachineCredential.tenant_id)
            & (Party.id == MachineCredential.made_by_party_id),
        )
        .where(MachineCredential.tenant_id == tenant.id)
        .order_by(MachineCredential.created_at.desc())
    )
    return [(key, maker or "") for key, maker in rows]


def renewable(key: MachineCredential) -> bool:
    """Made by a person on the keys page, not by the server."""
    return key.source_application in (_KEY_APPLICATION, CONNECTION_KEY_APPLICATION)


def connection_keys_in_use(db: Session, tenant_id: UUID) -> list[MachineCredential]:
    """Working keys for a connection, the replaced ones left out. Each was seen
    by who made it, and none ends when that person goes."""
    return list(
        db.scalars(
            select(MachineCredential)
            .where(
                MachineCredential.tenant_id == tenant_id,
                MachineCredential.source_application == CONNECTION_KEY_APPLICATION,
                MachineCredential.revoked_at.is_(None),
                (MachineCredential.expires_at.is_(None))
                | (MachineCredential.expires_at > datetime.now(UTC)),
                ~MachineCredential.label.contains(_REPLACED),
            )
            .order_by(MachineCredential.label)
        )
    )


def maker_left(db: Session, tenant_id: UUID, party_id: UUID | None) -> bool:
    """Whoever saw the key can no longer sign in, or may no longer make one."""
    if party_id is None:
        return False
    person = person_now(db, tenant_id, party_id, STAFF)
    return person is None or CONNECTION_KEYS not in person.permissions


def make_key(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    name: str,
    codes: Sequence[str],
    days: int,
    for_connection: bool = False,
    application: str = "",
) -> str:
    """The key itself, shown once; only its hash is stored."""
    name = name.strip()[:120]
    longest = resolve(db, KEY_LONGEST_DAYS, tenant_id=tenant.id)
    if not name:
        raise BadRequestError("A key needs a name")
    if not 1 <= days <= longest:
        raise BadRequestError(f"A key lasts 1 to {longest} days")
    wanted = sorted(set(codes))
    if not wanted:
        raise BadRequestError("A key needs at least one right")
    if not set(wanted) <= set(grantable_codes(db, tenant, actor)):
        raise ConflictError("A key cannot carry a right you may not give")
    if application and not for_connection:
        raise BadRequestError("Only a key for a connection names an application")
    if not for_connection and _tells_apart(wanted):
        raise BadRequestError(
            "Tick 'For a connection between two apps' and choose the application: "
            "these lists are read by one"
        )
    if for_connection:
        _may_make_connection_keys(db, tenant, actor)
        if _connection_rights(wanted) and not application:
            raise BadRequestError("Choose the application these rights are read by")
        if application:
            _may_name(db, tenant, application)
    taken = db.scalar(
        select(MachineCredential.id).where(
            MachineCredential.tenant_id == tenant.id, MachineCredential.label == name
        )
    )
    if taken is not None:
        raise ConflictError("A key with that name exists")
    raw = "dmk_" + secrets.token_urlsafe(32)
    try:
        key_hash = hash_machine_key(raw)
    except MachineKeyUnavailableError as exc:
        raise ConflictError("This installation is not set up for API keys") from exc
    row = MachineCredential(
        tenant_id=tenant.id,
        label=name,
        key_hash=key_hash,
        scopes=wanted,
        source_application=CONNECTION_KEY_APPLICATION
        if for_connection
        else _KEY_APPLICATION,
        for_application=application or None,
        made_by_party_id=actor.id,
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )
    db.add(row)
    db.flush()
    _audit(
        db,
        tenant,
        actor,
        "access_admin.api_key.create",
        "machine_credential",
        str(row.id),
        rights=wanted,
        for_connection=for_connection,
        application=application,
    )
    return raw


_REPLACED = " (replaced "


def renew_key(
    db: Session, tenant: Tenant, actor: Party, key_id: UUID, *, end_now: bool = False
) -> str:
    """A new key with the same name, rights, application and length of life,
    shown once. The old one works for the set hours more, never longer than it
    would have; with ``end_now`` it stops in this save."""
    old = db.scalar(
        select(MachineCredential)
        .where(
            MachineCredential.tenant_id == tenant.id,
            MachineCredential.id == key_id,
            MachineCredential.source_application.in_(
                (_KEY_APPLICATION, CONNECTION_KEY_APPLICATION)
            ),
        )
        .with_for_update()
    )
    now = datetime.now(UTC)
    if old is None:
        raise NotFoundError("Key not found")
    ends = None if old.expires_at is None else sessions.aware(old.expires_at)
    if old.revoked_at is not None or (ends is not None and ends <= now):
        raise ConflictError("A key that no longer works is not renewed")
    if _REPLACED in old.label:
        raise ConflictError("This key was renewed already")
    application = old.source_application
    if application == CONNECTION_KEY_APPLICATION:
        _may_make_connection_keys(db, tenant, actor)
    if not set(old.scopes or ()) <= set(grantable_codes(db, tenant, actor)):
        raise ConflictError("A key cannot carry a right you may not give")
    if not old.for_application and _tells_apart(old.scopes or ()):
        raise ConflictError(
            "This key names no application: make a new one for the application"
        )
    if application == CONNECTION_KEY_APPLICATION:
        _connection_rights(list(old.scopes or ()))
        if old.for_application:
            _may_name(db, tenant, old.for_application)
    longest = resolve(db, KEY_LONGEST_DAYS, tenant_id=tenant.id)
    days = longest
    if ends is not None:
        lived = (ends - sessions.aware(old.created_at)).days
        days = max(1, min(lived, longest))
    raw = "dmk_" + secrets.token_urlsafe(32)
    try:
        key_hash = hash_machine_key(raw)
    except MachineKeyUnavailableError as exc:
        raise ConflictError("This installation is not set up for API keys") from exc
    name = old.label
    if application == CONNECTION_KEY_APPLICATION:
        kept = timedelta(
            days=resolve(db, CONNECTION_KEY_OVERLAP_DAYS, tenant_id=tenant.id)
        )
    else:
        kept = timedelta(hours=resolve(db, KEY_OVERLAP_HOURS, tenant_id=tenant.id))
    until = now + kept
    old.expires_at = until if ends is None else min(until, ends)
    if end_now:
        old.expires_at, old.revoked_at, old.is_active = now, now, False
    old.label = f"{name[:90]}{_REPLACED}{old.id.hex[:8]})"
    db.flush()  # the name is free before the new key takes it
    row = MachineCredential(
        tenant_id=tenant.id,
        label=name,
        key_hash=key_hash,
        scopes=list(old.scopes or ()),
        source_application=application,
        for_application=old.for_application,
        made_by_party_id=actor.id,
        expires_at=now + timedelta(days=days),
    )
    db.add(row)
    db.flush()
    _audit(
        db,
        tenant,
        actor,
        "access_admin.api_key.renew",
        "machine_credential",
        str(row.id),
        replaced=str(old.id),
        old_until=old.expires_at.isoformat(),
    )
    return raw


def revoke_key(
    db: Session,
    tenant: Tenant,
    actor: Party,
    key_id: UUID,
    *,
    replaced_too: bool = False,
) -> None:
    ended = db.execute(
        update(MachineCredential)
        .where(
            MachineCredential.tenant_id == tenant.id,
            MachineCredential.id == key_id,
            MachineCredential.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC), is_active=False)
        .returning(MachineCredential.id)
        .execution_options(synchronize_session=False)
    ).first()
    if ended is None:
        raise NotFoundError("Key not found")
    _audit(
        db,
        tenant,
        actor,
        "access_admin.api_key.revoke",
        "machine_credential",
        str(key_id),
    )
    if not replaced_too:
        return
    name, application = db.execute(
        select(MachineCredential.label, MachineCredential.source_application).where(
            MachineCredential.tenant_id == tenant.id, MachineCredential.id == key_id
        )
    ).one()
    for old in db.scalars(
        select(MachineCredential.id).where(
            MachineCredential.tenant_id == tenant.id,
            MachineCredential.source_application == application,
            MachineCredential.revoked_at.is_(None),
            MachineCredential.label.startswith(
                f"{name[:90]}{_REPLACED}", autoescape=True
            ),
        )
    ).all():
        revoke_key(db, tenant, actor, old)
