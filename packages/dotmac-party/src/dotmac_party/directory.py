"""The one road to a person or company: look for doubles, then make or reuse;
change contact rows; and the one merge.

Two parties are never joined because a name, phone or e-mail is the same. A
likely double is shown to the person making one, among what they may see, and
they decide.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

import sqlalchemy as sa
from dotmac_kernel import account_notices, channels, party_held, portal_auth
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent import suppression_reason
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day, falls_on
from dotmac_kernel.field_cleaning import CLEANERS
from dotmac_kernel.identity_admin import (
    IdentityAdminRefusal,
    NewPersonValues,
    create_person,
    lock_parties,
    set_party_active,
)
from dotmac_kernel.machine_auth import CONNECTION_KEY_APPLICATION
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import (
    ExternalIdentityBinding,
    Party,
    PartyOrganization,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    PortalAccess,
    UserCredential,
)
from dotmac_kernel.person_now import holders
from dotmac_kernel.role_rights import is_super_administrator
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import Select, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_party import openers
from dotmac_party.contracts import (
    NOT_YOURSELF,
    OWN_MERGE,
    SIGNS_IN,
    TWICE,
    ContactConsentStatus,
    ContactVerificationStatus,
    PartyAccessHeld,
    PartyChangeRefused,
    PartyInvariantError,
    PartyMergeRefused,
    PartyNotFound,
    PartyRetireRefused,
    PartyStillHeld,
    PossibleDouble,
)
from dotmac_party.identity import move_identity
from dotmac_party.models import (
    CompanyContact,
    PartyContactPoint,
    PartyExternalReference,
    PartyIdentity,
    PartyMembership,
    PartyMerge,
    PartyRole,
)
from dotmac_party.queries import not_merged_away
from dotmac_party.service import (
    BY_OFFERS,
    CLAIMED,
    forget_uncounted_yes,
    set_contact_consent,
)

UNNAMED = "Contact without a name"
MERGE_RIGHT = "party.merge"
RETIRE_RIGHT = "party.retire"
AUDIT_CREATE = "party.party.create"
AUDIT_CONTACT = "party.contact.change"
AUDIT_MERGE = "party.party.merge"
AUDIT_RETIRE = "party.party.retire"
AUDIT_BRING_BACK = "party.party.bring_back"
#: Who can have confirmed a value. Staff can never choose "customer".
BY_CUSTOMER, BY_STAFF = "customer", "staff"
#: The employer's own record of a work mailbox (`note_work_address`). Kept apart
#: from a colleague's confirmation: the customer desk can't make one.
BY_EMPLOYER = "employer"


@dataclass(frozen=True, slots=True)
class Reach:
    """One way to reach a new party."""

    channel: str
    value: str


@dataclass(frozen=True, slots=True)
class NewPerson:
    first_name: str = ""
    last_name: str = ""
    reach: tuple[Reach, ...] = ()
    #: The likely doubles were shown and this is somebody else.
    confirmed_new: bool = False

    @property
    def shown(self) -> str:
        name = f"{self.first_name.strip()} {self.last_name.strip()}".strip()
        return name or UNNAMED


@dataclass(frozen=True, slots=True)
class NewCompany:
    name: str
    registered_name: str = ""
    reach: tuple[Reach, ...] = ()
    confirmed_new: bool = False


def normalised(channel: str, value: str) -> str:
    """Phone and e-mail are kept in the one cleaned form of the kernel."""
    text = value.strip()
    known = channels.find(channel)
    form = "phone" if channel == "phone" else known.address if known else ""
    if form in CLEANERS:
        try:
            return CLEANERS[form](text)
        except ValueError:
            message = f"{form} contact value is invalid"
            raise PartyInvariantError(message) from None
    if not text:
        raise PartyInvariantError("contact value must not be empty")
    return text


def held_address(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    channel: str,
    value: str | None = None,
) -> tuple[str, datetime] | None:
    """The address this person is held with on this channel, the main one
    first, and when it last became that. One only claimed (pending) is none.
    ``value``: only that address of theirs."""
    found = db.execute(
        sa.select(
            PartyContactPoint.normalized_value,
            PartyContactPoint.value_changed_at,
            PartyContactPoint.created_at,
        )
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_status
            != ContactVerificationStatus.PENDING.value,
            *(
                ()
                if value is None
                else (PartyContactPoint.normalized_value == normalised(channel, value),)
            ),
        )
        .order_by(PartyContactPoint.is_primary.desc(), PartyContactPoint.id)
        .limit(1)
    ).first()
    return None if found is None else (found[0], found[1] or found[2])


def ways_held(
    db: Session, tenant_id: UUID, party_id: UUID
) -> list[tuple[str, str, datetime, UUID | None]]:
    """``(channel, value, since, changed by)`` of every active e-mail and phone
    of this person, one only claimed (pending) left out."""
    rows = db.scalars(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type.in_(("email", "phone", "sms")),
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_status
            != ContactVerificationStatus.PENDING.value,
        )
        .order_by(PartyContactPoint.is_primary.desc(), PartyContactPoint.id)
    )
    return [
        (
            row.channel_type,
            row.normalized_value,
            row.value_changed_at or row.created_at,
            row.value_changed_by,
        )
        for row in rows
    ]


def _no_of(channel: str) -> tuple[str, ...]:
    """The kinds of contact way whose "no" counts on this channel: its own, and
    the phone's where the channel's address is a phone number."""
    listed = channels.find(channel)
    if listed is not None and listed.address == channels.PHONE:
        return tuple(dict.fromkeys((channel, "phone")))
    return (channel,)


def agreed_to_marketing(db: Session, tenant_id: UUID, channel: str, value: str) -> bool:
    """Whether the holder of this address said yes to marketing on this channel.
    A yes counts only from a record an offer may go to (:func:`_for_offers`):
    one that is only claimed counts for nobody. No record, a value that can't
    be read, or one "no" anywhere answers no."""
    try:
        wanted = normalised(channel, value)
    except PartyInvariantError:
        return False
    said = db.execute(
        sa.select(
            PartyContactPoint.channel_type,
            PartyContactPoint.consent_status,
            _for_offers().label("counts"),
        ).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type.in_(_no_of(channel)),
            PartyContactPoint.normalized_value == wanted,
            PartyContactPoint.is_active.is_(True),
        )
    ).all()
    return any(
        kind == channel and status == ContactConsentStatus.OPTED_IN.value and counts
        for kind, status, counts in said
    ) and all(status != ContactConsentStatus.OPTED_OUT.value for _, status, _ in said)


def withdrew_marketing(
    db: Session, tenant_id: UUID, channel: str, value: str, since: datetime
) -> bool:
    """Whether a "no" was said from this address after ``since``."""
    try:
        wanted = normalised(channel, value)
    except PartyInvariantError:
        return False
    return (
        db.scalar(
            sa.select(PartyContactPoint.id)
            .where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.channel_type == channel,
                PartyContactPoint.normalized_value == wanted,
                PartyContactPoint.consent_status
                == ContactConsentStatus.OPTED_OUT.value,
                PartyContactPoint.consent_captured_at > since,
            )
            .limit(1)
        )
        is not None
    )


def agree_to_marketing(
    db: Session,
    tenant_id: UUID,
    channel: str,
    value: str,
    *,
    party_id: UUID,
    source: str,
    at: datetime,
    shown: bool = True,
) -> int:
    """The holder of this address showed it is theirs and said yes: a yes on
    ``party_id``'s record of it, the one it was asked for, if that says nothing
    yet. Nobody else's record is written. A "no" anywhere stands, and then
    nothing is written. A row only claimed stays claimed: it is marked
    :data:`BY_OFFERS`, which opens offers on that yes and nothing else. How
    many records now say yes."""
    wanted = normalised(channel, value)
    points = db.scalars(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type.in_(_no_of(channel)),
            PartyContactPoint.normalized_value == wanted,
        )
        # held until the save ends: a "no" saved meanwhile is not written over
        .with_for_update()
    ).all()
    if any(p.consent_status == ContactConsentStatus.OPTED_OUT.value for p in points):
        return 0
    unsaid = [
        p
        for p in points
        if p.party_id == party_id
        and p.channel_type == channel
        and p.is_active
        and p.consent_status == ContactConsentStatus.UNKNOWN.value
    ]
    for point in unsaid:
        set_contact_consent(
            db,
            scope=TenantScope(tenant_id),
            contact_point_id=point.id,
            status=ContactConsentStatus.OPTED_IN,
            source=source,
            occurred_at=at,
        )
        if shown and point.verification_status == CLAIMED:
            point.verification_source = BY_OFFERS
    db.flush()
    return len(unsaid)


def refused_marketing(db: Session, tenant_id: UUID, channel: str, value: str) -> bool:
    """A "no" said anywhere by the holder of this address."""
    try:
        wanted = normalised(channel, value)
    except PartyInvariantError:
        return True
    return (
        db.scalar(
            sa.select(PartyContactPoint.id)
            .where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.channel_type.in_(_no_of(channel)),
                PartyContactPoint.normalized_value == wanted,
                PartyContactPoint.consent_status
                == ContactConsentStatus.OPTED_OUT.value,
            )
            .limit(1)
        )
        is not None
    )


def yes_for_offers(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    channel: str,
    value: str,
    name: str,
    source: str,
    at: datetime,
) -> tuple[UUID, bool] | None:
    """The holder of this address pressed a link sent to exactly it: a yes to
    offers, and nothing else. It never marks the address as confirmed by the
    person, so no sign-in, reset, payslip or contract comes to rely on it.

    One record gets the yes where several have the address: one not merely
    claimed first, then a main one, then the oldest. An address nobody has gets
    a new person, the address kept as claimed. Returns the party and whether it
    is new; None, with nothing written, when somebody said "no"."""
    tenant_id = scope.tenant_id
    wanted = normalised(channel, value)
    db.execute(
        sa.select(
            sa.func.pg_advisory_xact_lock(
                sa.func.hashtext(f"party.offers:{tenant_id}:{channel}:{wanted}")
            )
        )
    )
    if refused_marketing(db, tenant_id, channel, wanted):
        return None
    of_it = (
        PartyContactPoint.tenant_id == tenant_id,
        PartyContactPoint.channel_type == channel,
        PartyContactPoint.normalized_value == wanted,
    )
    party_id = db.scalar(
        sa.select(PartyContactPoint.party_id)
        .join(
            Party,
            sa.and_(
                Party.tenant_id == PartyContactPoint.tenant_id,
                Party.id == PartyContactPoint.party_id,
            ),
        )
        .where(*of_it, PartyContactPoint.is_active.is_(True), Party.is_active.is_(True))
        .order_by(
            (PartyContactPoint.verification_status == CLAIMED).asc(),
            PartyContactPoint.is_primary.desc(),
            PartyContactPoint.created_at,
            PartyContactPoint.id,
        )
        .limit(1)
    )
    new = party_id is None
    if new:
        party_id = make_person(
            db,
            scope=scope,
            can=lambda _right: False,  # asks nothing: doubles are not looked up
            actor=actor,
            person=NewPerson(first_name=name.strip()[:100], confirmed_new=True),
            actor_type="system",
        )
        db.add(
            PartyContactPoint(
                tenant_id=tenant_id,
                party_id=party_id,
                channel_type=channel,
                normalized_value=wanted,
                display_value=value.strip(),
                is_primary=True,
                verification_status=CLAIMED,
            )
        )
        db.flush()
    agree_to_marketing(
        db, tenant_id, channel, wanted, party_id=party_id, source=source, at=at
    )
    # a yes written before and never counted, because the address is only claimed
    for point in db.scalars(
        sa.select(PartyContactPoint)
        .where(
            *of_it,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.verification_status == CLAIMED,
            PartyContactPoint.consent_status == ContactConsentStatus.OPTED_IN.value,
        )
        .with_for_update()
    ):
        point.verification_source = BY_OFFERS
    db.flush()
    return party_id, new


def _for_offers() -> sa.ColumnElement[bool]:
    """Addresses an offer may go to: not only claimed, or claimed and then
    said yes to offers by whoever holds it."""
    return sa.or_(
        PartyContactPoint.verification_status != CLAIMED,
        PartyContactPoint.verification_source == BY_OFFERS,
    )


def receives_offers(db: Session, tenant_id: UUID, channel: str, value: str) -> bool:
    """Whether an offer would reach this address today: a yes that counts, and
    no "no" anywhere."""
    if not agreed_to_marketing(db, tenant_id, channel, value):
        return False
    return (
        db.scalar(
            sa.select(PartyContactPoint.id)
            .where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.channel_type == channel,
                PartyContactPoint.normalized_value == normalised(channel, value),
                PartyContactPoint.is_active.is_(True),
                PartyContactPoint.consent_status == ContactConsentStatus.OPTED_IN.value,
                _for_offers(),
            )
            .limit(1)
        )
        is not None
    )


def contact_addresses(
    db: Session,
    tenant_id: UUID,
    party_ids: Sequence[UUID],
    channel: str,
    *,
    offers: bool,
) -> list[tuple[UUID, str]]:
    """One active address each on this channel, the main one first. ``offers``
    says what the message is, and every caller says it: false for a message
    that is no offer, so a row opened for offers only is left out. It says
    nothing about consent: the sender asks that for itself."""
    if not party_ids:
        return []
    rows = db.execute(
        sa.select(PartyContactPoint.party_id, PartyContactPoint.normalized_value)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_active.is_(True),
            _for_offers()
            if offers
            else PartyContactPoint.verification_status != CLAIMED,
            PartyContactPoint.party_id.in_(list(party_ids)),
        )
        .order_by(
            PartyContactPoint.party_id,
            PartyContactPoint.is_primary.desc(),
            PartyContactPoint.id,
        )
    )
    found: dict[UUID, str] = {}
    for party_id, value in rows:
        found.setdefault(party_id, value)
    return list(found.items())


def primary_contacts(
    db: Session, tenant_id: UUID, party_ids: Sequence[UUID]
) -> dict[UUID, dict[str, str]]:
    """Each party's main active address per channel. The caller asks the right."""
    if not party_ids:
        return {}
    rows = db.execute(
        sa.select(
            PartyContactPoint.party_id,
            PartyContactPoint.channel_type,
            PartyContactPoint.normalized_value,
        ).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id.in_(list(party_ids)),
            PartyContactPoint.is_primary.is_(True),
            PartyContactPoint.is_active.is_(True),
        )
    )
    found: dict[UUID, dict[str, str]] = {}
    for party_id, channel, value in rows:
        found.setdefault(party_id, {})[channel] = value
    return found


def agreed_addresses(
    db: Session, tenant_id: UUID, channel: str
) -> list[tuple[UUID, str]]:
    """Everyone who may be sent marketing on this channel: party and address,
    one per address, by the rule of ``agreed_to_marketing``. The caller asks
    the right; never give the addresses to a page."""
    rows = db.execute(
        sa.select(PartyContactPoint.party_id, PartyContactPoint.normalized_value)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_active.is_(True),
            _for_offers(),
            PartyContactPoint.consent_status == ContactConsentStatus.OPTED_IN.value,
        )
        .order_by(PartyContactPoint.party_id, PartyContactPoint.id)
    )
    found: dict[str, UUID] = {}
    for party_id, value in rows:
        found.setdefault(value, party_id)
    return [
        (party_id, value)
        for value, party_id in found.items()
        if agreed_to_marketing(db, tenant_id, channel, value)
    ]


@dataclass(frozen=True, slots=True)
class LeftOut:
    """How many of the people who answered about offers get none on a channel."""

    no_address: int = 0
    stopped: int = 0
    no_yes: int = 0


def left_out_of_offers(
    db: Session, tenant_id: UUID, channel: str, reached: Collection[str]
) -> LeftOut:
    """Why the people who ever said yes or no to offers, on any channel, are not
    among ``reached`` (addresses on ``channel``): they have no address of its
    kind; they stopped it (a "no", or the stop list for marketing); or else no
    yes of theirs counts for it. Numbers only; the caller asks the right."""
    listed = channels.find(channel)
    if listed is not None and listed.address == channels.PHONE:
        kinds = tuple(dict.fromkeys((channel, "phone", *_phone_kinds())))
    else:
        kinds = (channel,)
    answered = sa.select(PartyContactPoint.party_id).where(
        PartyContactPoint.tenant_id == tenant_id,
        PartyContactPoint.is_active.is_(True),
        PartyContactPoint.consent_status != ContactConsentStatus.UNKNOWN.value,
    )
    held: dict[UUID, set[str]] = {}
    for party_id, kind, value in db.execute(
        sa.select(
            PartyContactPoint.party_id,
            PartyContactPoint.channel_type,
            PartyContactPoint.normalized_value,
        ).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.is_active.is_(True),
            PartyContactPoint.party_id.in_(answered),
        )
    ):
        values = held.setdefault(party_id, set())
        if kind in kinds:
            values.add(value)
    wanted = set(reached)
    no_address = stopped = no_yes = 0
    for values in held.values():
        if not values:
            no_address += 1
        elif values & wanted:
            continue
        elif any(
            refused_marketing(db, tenant_id, channel, value)
            or suppression_reason(
                db, tenant_id, channel=channel, address=value, category="marketing"
            )
            for value in values
        ):
            stopped += 1
        else:
            no_yes += 1
    return LeftOut(no_address, stopped, no_yes)


def _audit(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    action: str,
    party_id: UUID,
    details: dict[str, object],
    *,
    actor_type: str = "user",
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        # a system actor (a public form) is no person of the company
        actor_party_id=actor if actor_type == "user" else None,
        actor_type=actor_type,
        actor_id=str(actor),
        action=action,
        entity_type="party",
        entity_id=str(party_id),
        details=details,
    )


def find_doubles(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    kind: PartyType,
    name: str,
    reach: Sequence[Reach] = (),
) -> tuple[tuple[UUID, str], ...]:
    """``(party id, shown name)`` among what the person may see, at most 20."""
    tenant_id = scope.tenant_id
    seen = openers.visible_parties(db, tenant_id, can)
    # and the contacts of seen companies, whose ways this person reads
    seen |= set(openers.contact_people(db, tenant_id, can))
    if not seen:
        return ()
    same: list[sa.ColumnElement[bool]] = []
    if name.strip() and name != UNNAMED:
        same.append(sa.func.lower(Party.display_name) == name.strip().lower())
    values = [normalised(r.channel, r.value) for r in reach]
    if values:
        same.append(
            Party.id.in_(
                sa.select(PartyContactPoint.party_id).where(
                    PartyContactPoint.tenant_id == tenant_id,
                    PartyContactPoint.normalized_value.in_(values),
                )
            )
        )
    if not same:
        return ()
    rows = db.execute(
        sa.select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == tenant_id,
            Party.party_type == kind,
            Party.is_active.is_(True),
            Party.id.in_(seen),
            sa.or_(*same),
        )
        .order_by(Party.display_name, Party.id)
        .limit(20)
    )
    return tuple((row[0], row[1]) for row in rows)


def address_holders(
    tenant_id: UUID, value: str, *, proved_only: bool, party_id: UUID | None = None
) -> Select[tuple[UUID]]:
    """The question "whose address is this" (``value`` as ``normalised``), for a
    query to join or read; with ``party_id``, "is it theirs". ``proved_only``:
    an address somebody only claimed is nobody's, so it opens nothing."""
    asked = select(PartyContactPoint.party_id).where(
        PartyContactPoint.tenant_id == tenant_id,
        PartyContactPoint.normalized_value == value,
        PartyContactPoint.is_active.is_(True),
        not_merged_away(tenant_id),
    )
    if proved_only:
        asked = asked.where(PartyContactPoint.verification_status != CLAIMED)
    if party_id is not None:
        asked = asked.where(PartyContactPoint.party_id == party_id)
    return asked


def birthdays_on(
    tenant_id: Any,
    days: Sequence[date],
    *,
    leap: str,
    living: bool = False,
) -> Select[tuple[UUID]]:
    """The persons whose birthday falls on one of ``days``, for a query to join
    or read; ``tenant_id`` is a value or the outer query's column. ``leap``:
    when 29 February comes in other years. ``living``: not those who died."""
    asked = select(PartyIdentity.party_id).where(
        PartyIdentity.tenant_id == tenant_id,
        or_(*(falls_on(PartyIdentity.date_of_birth, day, leap) for day in days)),
    )
    if living:
        asked = asked.where(PartyIdentity.died_on.is_(None))
    return asked


def birthdays_of(db: Session, party_ids: Sequence[UUID]) -> dict[UUID, tuple[int, int]]:
    """``(month, day)`` of each person's birthday; never the year."""
    rows = db.execute(
        select(PartyIdentity.party_id, PartyIdentity.date_of_birth).where(
            PartyIdentity.party_id.in_(list(party_ids)),
            PartyIdentity.date_of_birth.is_not(None),
        )
    )
    return {party_id: (born.month, born.day) for party_id, born in rows}


def merged_into(db: Session, tenant_id: UUID, party_id: UUID) -> UUID:
    """The one that stays, when ``party_id`` was merged away; else itself. What
    still names the old one keeps leading there."""
    seen: set[UUID] = set()
    while party_id not in seen:
        seen.add(party_id)
        kept = db.scalar(
            sa.select(PartyMerge.kept_party_id).where(
                PartyMerge.tenant_id == tenant_id,
                PartyMerge.merged_party_id == party_id,
            )
        )
        if kept is None:
            break
        party_id = kept
    return party_id


def kept_party(db: Session, tenant_id: UUID, party_id: UUID) -> UUID:
    """`merged_into`, for whoever asks without knowing whether party's tables
    are in this database (legal holds)."""
    connection = db.connection()
    table = PartyMerge.__table__
    mapped = connection.get_execution_options().get("schema_translate_map") or {}
    schema = mapped.get(table.schema, table.schema)
    if not sa.inspect(connection).has_table(table.name, schema=schema):
        return party_id
    return merged_into(db, tenant_id, party_id)


def existing_party(
    db: Session, *, scope: TenantScope, can: Callable[[str], bool], party_id: UUID
) -> Party:
    """A party picked to get one more role. Only one the person may see. A
    merged one leads to the one that stays."""
    party_id = merged_into(db, scope.tenant_id, party_id)
    if party_id not in openers.visible_parties(db, scope.tenant_id, can):
        raise PartyNotFound("this person or company was not found")
    party = openers.locked_party(db, scope.tenant_id, party_id)
    if not party.is_active:
        raise PartyInvariantError("this person or company is switched off")
    return party


def _add_reach(
    db: Session, tenant_id: UUID, party_id: UUID, reach, *, by_staff: UUID | None
) -> None:
    """``by_staff``: who typed them, where staff did."""
    seen: set[str] = set()
    for item in reach:
        value = normalised(item.channel, item.value)
        db.add(
            PartyContactPoint(
                tenant_id=tenant_id,
                party_id=party_id,
                channel_type=item.channel,
                normalized_value=value,
                display_value=item.value.strip(),
                is_primary=item.channel not in seen,
                source=BY_STAFF if by_staff else None,
                value_changed_by=by_staff,
            )
        )
        seen.add(item.channel)
    db.flush()


def make_person(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    person: NewPerson,
    actor_type: str = "user",
) -> UUID:
    """Make a person. The caller checks the right of the record it is for, and
    writes that record in the same transaction: a party without one is seen by
    nobody."""
    tenant_id = scope.tenant_id
    if not person.confirmed_new:
        found = find_doubles(
            db,
            scope=scope,
            can=can,
            kind=PartyType.person,
            name=person.shown,
            reach=person.reach,
        )
        if found:
            raise PossibleDouble(found)
    openers.remember(db, tenant_id)
    party_id, now = uuid4(), datetime.now(UTC)
    with conflict_savepoint(db):
        create_person(
            db,
            values=NewPersonValues(
                id=party_id,
                tenant_id=tenant_id,
                email=None,
                display_name=person.shown,
                first_name=person.first_name.strip(),
                last_name=person.last_name.strip(),
                is_active=True,
                custom_fields={},
                created_at=now,
                updated_at=now,
            ),
        )
        _add_reach(
            db,
            tenant_id,
            party_id,
            person.reach,
            by_staff=actor if actor_type == "user" else None,
        )
        _audit(
            db,
            tenant_id,
            actor,
            AUDIT_CREATE,
            party_id,
            {"kind": "person"},
            actor_type=actor_type,
        )
    return party_id


def insert_company(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    name: str,
    registered_name: str,
    email: str | None,
) -> None:
    """The one place a company is built. It asks nothing, checks no likely double
    and writes no history: `make_company` does, and the caller's savepoint
    holds a refusal."""
    db.add(
        Party(
            id=party_id,
            tenant_id=tenant_id,
            party_type=PartyType.organization,
            display_name=name,
            email=email,
        )
    )
    db.flush()
    db.add(PartyOrganization(party_id=party_id, legal_name=registered_name))
    db.flush()


def make_company(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    company: NewCompany,
) -> UUID:
    """Asks no right to make one: the caller's own step has asked it. `can` only
    decides which likely doubles are named."""
    tenant_id = scope.tenant_id
    name = company.name.strip()
    if not name:
        raise PartyInvariantError("a company has a name")
    if not company.confirmed_new:
        found = find_doubles(
            db,
            scope=scope,
            can=can,
            kind=PartyType.organization,
            name=name,
            reach=company.reach,
        )
        if found:
            raise PossibleDouble(found)
    openers.remember(db, tenant_id)
    party_id = uuid4()
    with conflict_savepoint(db):
        insert_company(
            db,
            tenant_id=tenant_id,
            party_id=party_id,
            name=name,
            registered_name=company.registered_name.strip() or name,
            email=None,
        )
        _add_reach(db, tenant_id, party_id, company.reach, by_staff=actor)
        _audit(db, tenant_id, actor, AUDIT_CREATE, party_id, {"kind": "company"})
    return party_id


def rename_person(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    first_name: str,
    last_name: str,
) -> None:
    party = openers.require_change(
        db, scope=scope, party_id=party_id, through=through, can=can
    )
    profile = db.get(PartyPerson, party_id)
    if profile is None:
        raise PartyInvariantError("not a person")
    profile.first_name, profile.last_name = first_name.strip(), last_name.strip()
    party.display_name = NewPerson(first_name, last_name).shown
    db.flush()
    _audit(db, scope.tenant_id, actor, AUDIT_CONTACT, party_id, {"name": True})
    openers.notify_renamed(db, scope.tenant_id, party_id)


def set_name(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    name: str,
) -> None:
    """One name for a person or company, given as it is shown: for a record that
    shows it in one piece. The same rule as any change of a party's data."""
    party = openers.require_change(
        db, scope=scope, party_id=party_id, through=through, can=can
    )
    name = " ".join(name.split())[:200]
    if not name:
        raise PartyInvariantError("a name is needed")
    if party.display_name == name:
        return
    if (person := db.get(PartyPerson, party_id)) is not None:
        first, _, last = name.partition(" ")
        person.first_name, person.last_name = first[:100], last[:100]
    elif (company := db.get(PartyOrganization, party_id)) is not None:
        company.legal_name = name
    party.display_name = name
    db.flush()
    _audit(db, scope.tenant_id, actor, AUDIT_CONTACT, party_id, {"name": True})
    openers.notify_renamed(db, scope.tenant_id, party_id)


def _signs_in(db: Session, tenant_id: UUID, party_id: UUID, value: str) -> bool:
    """Whether a portal sign-in of this person uses the e-mail."""
    return (
        db.scalar(
            sa.select(PortalAccess.id)
            .where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.party_id == party_id,
                sa.func.lower(PortalAccess.email) == value.lower(),
                PortalAccess.is_active.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def _tell_old(
    db: Session, tenant_id: UUID, address: str, key: str, *, channel: str = "email"
) -> None:
    """An address the person relies on hears of a change."""
    if not address or channel not in ("email", "phone", "sms"):
        return
    words = "e-mail address" if channel == "email" else "phone number"
    subject = f"A change of your {words} was asked for"
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel="email" if channel == "email" else "sms",
        category="account.access",
        address=address,
        subject=subject if channel == "email" else None,
        text=f"{subject}.\nIf you did not ask for it, tell us now.\n",
        template_provenance="party:contact_change",
    )


def _keep_old(db: Session, point: PartyContactPoint, value: str) -> None:
    """An address that stops being theirs still hears of their account for a
    while (`dotmac_kernel.account_notices`)."""
    if point.channel_type in ("email", "phone", "sms"):
        account_notices.address_gone(
            db,
            tenant_id=point.tenant_id,
            party_id=point.party_id,
            channel="email" if point.channel_type == "email" else "sms",
            old=value,
        )


def _way(db: Session, tenant_id: UUID, contact_point_id: UUID) -> PartyContactPoint:
    point = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.id == contact_point_id,
        )
        .with_for_update()
    )
    if point is None:
        raise PartyNotFound("contact row not found")
    return point


def _main_of(
    db: Session, tenant_id: UUID, party_id: UUID, channel: str
) -> PartyContactPoint | None:
    return db.scalar(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_primary.is_(True),
            PartyContactPoint.is_active.is_(True),
        )
    )


def _number_left(db: Session, point: PartyContactPoint, was: str) -> None:
    """A value stopped being this person's. A yes belongs to the value it was
    given for, a "no" stays. For a phone number, the person's other rows with it
    go too: one only there for a yes ends; an account that wrote from it stays,
    without the yes."""
    if point.channel_type != "phone":
        return
    for other in db.scalars(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == point.tenant_id,
            PartyContactPoint.party_id == point.party_id,
            PartyContactPoint.channel_type.in_(_phone_kinds()),
            PartyContactPoint.normalized_value == was,
            PartyContactPoint.id != point.id,
        )
    ):
        forget_uncounted_yes(other, source="number left", new_value=True)
        if other.provider is None and other.consent_status != (
            ContactConsentStatus.OPTED_OUT.value
        ):
            other.is_active, other.is_primary = False, False
    db.flush()


def _phone_kinds() -> tuple[str, ...]:
    """The other kinds of contact way whose address is a phone number."""
    return tuple(
        one.code
        for one in channels.declared().values()
        if one.address == channels.PHONE and one.code != "phone"
    )


def verify_contact_value(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    contact_point_id: UUID,
) -> None:
    """A colleague has seen that the value reaches the person."""
    tenant_id = scope.tenant_id
    point = _way(db, tenant_id, contact_point_id)
    openers.require_way_change(
        db, scope=scope, party_id=point.party_id, through=through, can=can
    )
    confirm_contact_value(db, scope=scope, contact_point_id=point.id, by=BY_STAFF)
    _audit(
        db,
        tenant_id,
        actor,
        AUDIT_CONTACT,
        point.party_id,
        {"channel": point.channel_type, "verified": point.display_value},
    )


def make_main_value(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    contact_point_id: UUID,
) -> None:
    """Where the main e-mail is one they sign in with, only a verified value
    takes its place, and the old address is told. The sign-in itself moves only
    on the portal access page."""
    tenant_id = scope.tenant_id
    point = _way(db, tenant_id, contact_point_id)
    openers.require_way_change(
        db, scope=scope, party_id=point.party_id, through=through, can=can
    )
    if not point.is_active:
        raise PartyInvariantError("an ended value cannot be the main one")
    old = _main_of(db, tenant_id, point.party_id, point.channel_type)
    if old is not None and old.id == point.id:
        return
    signed = (
        old is not None
        and point.channel_type == "email"
        and _signs_in(db, tenant_id, point.party_id, old.normalized_value)
    )
    if signed and point.verification_status != (
        ContactVerificationStatus.VERIFIED.value
    ):
        raise PartyInvariantError("verify the new address first")
    if old is not None:
        old.is_primary = False
        db.flush()
    point.is_primary = True
    db.flush()
    if signed and old is not None:
        _tell_old(
            db,
            tenant_id,
            old.normalized_value,
            f"contact-main:{point.id}:{old.id}:"
            f"{company_day(db, tenant_id, datetime.now(UTC))}",
        )
    openers.notify_changed(db, tenant_id, point.party_id)
    _audit(
        db,
        tenant_id,
        actor,
        AUDIT_CONTACT,
        point.party_id,
        {"channel": point.channel_type, "main": point.display_value},
    )


def end_contact_value(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    contact_point_id: UUID,
) -> None:
    tenant_id = scope.tenant_id
    point = _way(db, tenant_id, contact_point_id)
    openers.require_way_change(
        db, scope=scope, party_id=point.party_id, through=through, can=can
    )
    if point.channel_type == "email" and _signs_in(
        db, tenant_id, point.party_id, point.normalized_value
    ):
        raise PartyInvariantError("they sign in with it: move the sign-in first")
    point.is_active, point.is_primary = False, False
    forget_uncounted_yes(point, source="ended", new_value=True)
    db.flush()
    _number_left(db, point, point.normalized_value)
    _keep_old(db, point, point.normalized_value)
    openers.notify_changed(db, tenant_id, point.party_id)
    _audit(
        db,
        tenant_id,
        actor,
        AUDIT_CONTACT,
        point.party_id,
        {"channel": point.channel_type, "ended": point.display_value},
    )


def change_contact_value(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    contact_point_id: UUID,
    value: str,
) -> PartyContactPoint:
    """A new value is not checked, and what was given to the old one stops.

    A main e-mail they sign in with is not overwritten: the new one is added
    beside it, to be verified and made main, and the old address is told."""
    tenant_id = scope.tenant_id
    point = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.id == contact_point_id,
        )
        .with_for_update()
    )
    if point is None:
        raise PartyNotFound("contact row not found")
    openers.require_way_change(
        db, scope=scope, party_id=point.party_id, through=through, can=can
    )
    clean = normalised(point.channel_type, value)
    if clean == point.normalized_value:
        return point
    old = point.display_value
    was = point.normalized_value
    theirs = point.verification_source == BY_CUSTOMER and point.verified_at
    if point.channel_type == "email" and _signs_in(
        db, tenant_id, point.party_id, point.normalized_value
    ):
        add_contact_value(
            db,
            scope=scope,
            can=can,
            actor=actor,
            through=through,
            party_id=point.party_id,
            channel="email",
            value=value,
        )
        _tell_old(
            db,
            tenant_id,
            point.normalized_value,
            f"contact-change:{uuid5(point.id, clean)}:"
            f"{company_day(db, tenant_id, datetime.now(UTC))}",
        )
        return point
    forget_uncounted_yes(point, source="value changed", new_value=True)
    point.normalized_value, point.display_value = clean, value.strip()
    point.source = BY_STAFF
    point.verification_status = ContactVerificationStatus.UNVERIFIED.value
    point.verified_at, point.verification_source = None, None
    point.value_changed_at, point.value_changed_by = datetime.now(UTC), actor
    db.flush()
    _number_left(db, point, was)
    _keep_old(db, point, was)
    if theirs:  # what the person confirmed themselves hears of being changed
        _tell_old(
            db,
            tenant_id,
            old or "",
            f"contact-change:{uuid5(point.id, clean)}:"
            f"{company_day(db, tenant_id, datetime.now(UTC))}",
            channel=point.channel_type,
        )
    openers.notify_changed(db, tenant_id, point.party_id)
    _audit(
        db,
        tenant_id,
        actor,
        AUDIT_CONTACT,
        point.party_id,
        {"channel": point.channel_type, "from": old, "to": point.display_value},
    )
    return point


def add_contact_value(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    channel: str,
    value: str,
    claimed: bool = False,
) -> None:
    """One more phone or e-mail for a person, unchecked, under the same rights
    as changing one. A value they have in use is left as it is; one that was
    ended comes back into use as a new one would, a "no" to offers kept.
    ``claimed``: taken from somebody's message, so nothing goes to it until
    confirmed."""
    tenant_id = scope.tenant_id
    openers.require_way_change(
        db, scope=scope, party_id=party_id, through=through, can=can
    )
    clean = normalised(channel, value)
    had = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.normalized_value == clean,
        )
        .order_by(PartyContactPoint.is_active.desc())
        .limit(1)
        .with_for_update()
    )
    if had is None:
        db.add(
            PartyContactPoint(
                tenant_id=tenant_id,
                party_id=party_id,
                channel_type=channel,
                normalized_value=clean,
                display_value=value.strip(),
                is_primary=False,
                source=None if claimed else BY_STAFF,
                value_changed_by=None if claimed else actor,
                **({"verification_status": CLAIMED} if claimed else {}),
            )
        )
    elif had.is_active:
        return
    else:
        # D-1709: nothing said about it before it was ended counts now, but a "no"
        forget_uncounted_yes(had, source="added again")
        had.is_active, had.is_primary = True, False
        had.display_value = value.strip()
        had.source = None if claimed else BY_STAFF
        had.verification_status = (
            CLAIMED if claimed else ContactVerificationStatus.UNVERIFIED.value
        )
        had.verification_source, had.verified_at = None, None
        had.value_changed_at = datetime.now(UTC)
        had.value_changed_by = None if claimed else actor
    db.flush()
    openers.notify_changed(db, tenant_id, party_id)
    _audit(
        db,
        tenant_id,
        actor,
        AUDIT_CONTACT,
        party_id,
        {"channel": channel, "added": value.strip()},
    )


def mark_claimed(db: Session, tenant_id: UUID, party_id: UUID) -> int:
    """Before a person is joined into another on somebody's say-so: none of
    their addresses is the other's proven one. How many."""
    points = db.scalars(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
        )
    ).all()
    for point in points:
        point.verification_status = CLAIMED
        point.verification_source, point.verified_at = None, None
        point.is_primary = False
    db.flush()
    return len(points)


def confirm_contact_value(
    db: Session,
    *,
    scope: TenantScope,
    contact_point_id: UUID,
    by: str,
) -> None:
    """``by`` is set by the road, never chosen by the person: ``customer`` only
    after a code or link sent to exactly this value."""
    if by not in (BY_CUSTOMER, BY_STAFF, BY_EMPLOYER):
        raise PartyInvariantError("unknown confirmation")
    point = db.scalar(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == scope.tenant_id,
            PartyContactPoint.id == contact_point_id,
        )
    )
    if point is None:
        raise PartyNotFound("contact row not found")
    if by != BY_CUSTOMER and point.verification_source == BY_CUSTOMER:
        return  # a colleague adds nothing to the person's own confirmation
    if by == BY_STAFF and point.verification_source == BY_EMPLOYER:
        return
    forget_uncounted_yes(point, source="confirmed")
    point.verification_status = ContactVerificationStatus.VERIFIED.value
    point.verification_source, point.verified_at = by, datetime.now(UTC)
    # D-1748: only the holder's own confirmation opens a yes on another channel
    if point.channel_type == "phone" and by == BY_CUSTOMER:
        _open_offers(db, point)
    db.flush()


def _open_offers(db: Session, phone: PartyContactPoint) -> None:
    """The number is the person's: a yes written for it on another channel
    counts for offers. The confirmation itself is never copied: no code ever
    went to that account."""
    for other in db.scalars(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == phone.tenant_id,
            PartyContactPoint.party_id == phone.party_id,
            PartyContactPoint.channel_type.in_(_phone_kinds()),
            PartyContactPoint.normalized_value == phone.normalized_value,
            PartyContactPoint.verification_status == CLAIMED,
            PartyContactPoint.consent_status == ContactConsentStatus.OPTED_IN.value,
        )
    ):
        other.verification_source = BY_OFFERS


def say_yes(
    db: Session,
    *,
    scope: TenantScope,
    party_id: UUID,
    channel: str,
    value: str,
    source: str,
    at: datetime,
    shown: bool = False,
) -> int:
    """This person said yes to offers on ``channel`` at this number or address.
    A yes opens offers and nothing else. The one maker of the row for a channel
    a person has no way on yet: always only claimed, never the main one, and
    open to offers only where the number is shown to be theirs (``shown``: they
    pressed the link or gave the code sent there, or wrote from it; or the
    phone row with it is not itself only claimed). A row that is there keeps
    what it is. How many rows now say yes."""
    tenant_id = scope.tenant_id
    wanted = normalised(channel, value)
    if refused_marketing(db, tenant_id, channel, wanted):
        return 0
    # ended rows too: one that ended with the number still holds its place
    of_theirs = db.scalars(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type.in_((channel, "phone")),
            PartyContactPoint.normalized_value == wanted,
        )
        .with_for_update()
    ).all()
    proven = shown or any(
        p.channel_type == "phone" and p.is_active and p.verification_status != CLAIMED
        for p in of_theirs
    )
    on_channel = [p for p in of_theirs if p.channel_type == channel]
    if on_channel and not any(p.is_active for p in on_channel):
        # it comes back as a new claim, with nothing it held before
        back = on_channel[0]
        forget_uncounted_yes(back, source="brought back", new_value=True)
        back.is_active, back.is_primary = True, False
        back.verification_status, back.verified_at = CLAIMED, None
        back.verification_source = BY_OFFERS if proven else None
        db.flush()
    elif not on_channel:
        db.add(
            PartyContactPoint(
                tenant_id=tenant_id,
                party_id=party_id,
                channel_type=channel,
                normalized_value=wanted,
                display_value=value.strip(),
                is_primary=False,
                verification_status=CLAIMED,
                verification_source=BY_OFFERS if proven else None,
            )
        )
        db.flush()
    # a yes alone never opens a number that is only claimed
    said = agree_to_marketing(
        db,
        tenant_id,
        channel,
        wanted,
        party_id=party_id,
        source=source,
        at=at,
        shown=proven,
    )
    if proven:
        for point in db.scalars(
            sa.select(PartyContactPoint).where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.party_id == party_id,
                PartyContactPoint.channel_type == channel,
                PartyContactPoint.normalized_value == wanted,
                PartyContactPoint.verification_status == CLAIMED,
                PartyContactPoint.consent_status == ContactConsentStatus.OPTED_IN.value,
            )
        ):
            point.verification_source = BY_OFFERS
        db.flush()
    return said


def _relied_on(
    db: Session, tenant_id: UUID, party_id: UUID, channel: str, new: str
) -> set[tuple[str, str]]:
    """(channel, address) that hear of a new one: the main and the self-confirmed
    ones of its kind, and every address they sign in with."""
    found = {
        (channel, value)
        for value in db.scalars(
            sa.select(PartyContactPoint.normalized_value).where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.party_id == party_id,
                PartyContactPoint.channel_type == channel,
                PartyContactPoint.is_active.is_(True),
                sa.or_(
                    PartyContactPoint.is_primary.is_(True),
                    PartyContactPoint.verification_source == BY_CUSTOMER,
                ),
            )
        )
    }
    signs_in = db.scalars(
        sa.select(PortalAccess.email).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.party_id == party_id,
            PortalAccess.is_active.is_(True),
        )
    ).all()
    party = db.get(Party, party_id)
    if party is not None and party.tenant_id == tenant_id and party.email:
        signs_in = [*signs_in, party.email]
    found |= {("email", value.strip().lower()) for value in signs_in}
    return {(how, value) for how, value in found if value != new}


def note_work_address(
    db: Session, *, scope: TenantScope, party_id: UUID, actor: UUID, value: str
) -> None:
    """The employer says this is the mailbox it gave somebody who works for it.
    Added if new, never made the main one, and marked as the employer's. The
    caller has asked the right and knows the person is on its staff."""
    clean = normalised("email", value)
    point = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == scope.tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == "email",
            PartyContactPoint.normalized_value == clean,
        )
        .order_by(PartyContactPoint.is_active.desc())
        .limit(1)
        .with_for_update()
    )
    if point is None:
        point = PartyContactPoint(
            tenant_id=scope.tenant_id,
            party_id=party_id,
            channel_type="email",
            normalized_value=clean,
            display_value=value.strip(),
            is_primary=False,
        )
        db.add(point)
        db.flush()
    forget_uncounted_yes(point, source="work address")
    point.is_active = True
    if point.verification_source != BY_CUSTOMER:
        confirm_contact_value(
            db, scope=scope, contact_point_id=point.id, by=BY_EMPLOYER
        )
    _audit(
        db,
        scope.tenant_id,
        actor,
        AUDIT_CONTACT,
        party_id,
        {"channel": "email", "work_address": clean},
    )


def stop_own_confirmation(
    db: Session, *, scope: TenantScope, party_id: UUID, point_id: str
) -> bool:
    """The person no longer counts one of their addresses as theirs. It stays on
    record, unconfirmed; the main one is left to whoever manages people."""
    try:
        wanted = UUID(point_id)
    except ValueError:
        return False
    point = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == scope.tenant_id,
            PartyContactPoint.id == wanted,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.verification_source == BY_CUSTOMER,
        )
        .with_for_update()
    )
    if point is None or point.is_primary:
        return False
    # D-1747: the address is no longer theirs, so no yes was said for it
    forget_uncounted_yes(point, source="no longer theirs", new_value=True)
    point.verification_status = ContactVerificationStatus.UNVERIFIED.value
    point.verification_source = None
    point.verified_at = None
    db.flush()
    # D-1753: offers go by the SMS and WhatsApp rows of a number
    _number_left(db, point, point.normalized_value)
    _keep_old(db, point, point.normalized_value)
    openers.notify_changed(db, scope.tenant_id, party_id)
    _audit(
        db,
        scope.tenant_id,
        party_id,
        AUDIT_CONTACT,
        party_id,
        {"channel": point.channel_type, "stopped_by_themselves": point.display_value},
    )
    return True


def record_own_confirmation(
    db: Session, *, scope: TenantScope, party_id: UUID, channel: str, value: str
) -> None:
    """The person themselves showed this address is theirs, by a code sent
    there. Added if new and never made the main one. A new one is told to the
    address they sign in with, the main one and what they confirmed before.
    Confirming again keeps the first date."""
    tenant_id = scope.tenant_id
    clean = normalised(channel, value)
    point = db.scalar(
        sa.select(PartyContactPoint)
        .where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.normalized_value == clean,
        )
        .order_by(PartyContactPoint.is_active.desc())
        .limit(1)
        .with_for_update()
    )
    new = (
        point is None or not point.is_active or point.verification_source != BY_CUSTOMER
    )
    others = _relied_on(db, tenant_id, party_id, channel, clean)
    if point is None:
        point = PartyContactPoint(
            tenant_id=tenant_id,
            party_id=party_id,
            channel_type=channel,
            normalized_value=clean,
            display_value=value.strip(),
            is_primary=False,
        )
        db.add(point)
        db.flush()
    forget_uncounted_yes(point, source="confirmed by themselves")
    point.is_active = True
    if new:
        confirm_contact_value(
            db, scope=scope, contact_point_id=point.id, by=BY_CUSTOMER
        )
    openers.notify_changed(db, tenant_id, party_id)
    _audit(
        db,
        tenant_id,
        party_id,
        AUDIT_CONTACT,
        party_id,
        {"channel": channel, "confirmed_by_themselves": clean},
    )
    for how, other in sorted(others) if new else ():
        _tell_old(
            db,
            tenant_id,
            other,
            f"contact-added:{uuid5(point.id, other)}:"
            f"{company_day(db, tenant_id, datetime.now(UTC))}",
            channel=how,
        )


def change_way(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    channel: str,
    value: str,
) -> None:
    """A new value for the existing phone or e-mail: the main one, or the only
    one. With none, or several and no main one, nothing is guessed."""
    points = db.scalars(
        sa.select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == scope.tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.is_active.is_(True),
        )
    ).all()
    chosen = [p for p in points if p.is_primary] or list(points)
    if len(chosen) != 1:
        raise PartyInvariantError("there is not exactly one such value to change")
    change_contact_value(
        db,
        scope=scope,
        can=can,
        actor=actor,
        through=through,
        contact_point_id=chosen[0].id,
        value=value,
    )


def change_kind(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    through: openers.Through,
    party_id: UUID,
    company: bool,
) -> bool:
    """Correct a person that is a company, or the other way round. Returns
    whether anything changed. Refused where the old kind has data of its own."""
    party = openers.require_change(
        db, scope=scope, party_id=party_id, through=through, can=can
    )
    wanted = PartyType.organization if company else PartyType.person
    if party.party_type == wanted:
        return False
    tenant_id = scope.tenant_id
    # Nothing makes a membership any more (28 December); rows a database
    # already holds would be stranded, so the refusal stays. Also in `merge`.
    if db.scalar(
        sa.select(PartyMembership.id)
        .where(
            PartyMembership.tenant_id == tenant_id,
            sa.or_(
                PartyMembership.person_party_id == party_id,
                PartyMembership.organization_party_id == party_id,
            ),
        )
        .limit(1)
    ):
        raise PartyInvariantError("end its memberships first")
    held_as = (
        CompanyContact.person_party_id if company else (CompanyContact.company_party_id)
    )
    if db.scalar(
        sa.select(CompanyContact.id)
        .where(CompanyContact.tenant_id == tenant_id, held_as == party_id)
        .limit(1)
    ):
        raise PartyInvariantError("it is named as a company contact")
    identity = db.scalar(
        sa.select(PartyIdentity).where(
            PartyIdentity.tenant_id == tenant_id, PartyIdentity.party_id == party_id
        )
    )
    if identity is not None:
        own = (
            (
                identity.date_of_birth,
                identity.gender,
                identity.identity_number_secret_sealed,
            )
            if company
            else (identity.website,)
        )
        if any(value is not None for value in own):
            raise PartyInvariantError("clear the identity details of the old kind")
    with conflict_savepoint(db):
        old = db.get(PartyPerson if company else PartyOrganization, party_id)
        was: dict[str, str] = {}
        if old is not None:
            names = ("first_name", "last_name") if company else ("legal_name",)
            was = {name: str(getattr(old, name)) for name in names}
            db.delete(old)
            db.flush()
        party.party_type = wanted
        if company:
            db.add(PartyOrganization(party_id=party_id, legal_name=party.display_name))
        else:
            # one text is not split by guess
            db.add(
                PartyPerson(
                    party_id=party_id,
                    first_name=party.display_name[:100],
                    last_name="",
                )
            )
        db.flush()
        _audit(
            db,
            tenant_id,
            actor,
            AUDIT_CONTACT,
            party_id,
            {"kind": wanted.value, **was},
        )
    return True


def may_merge_own(db: Session, tenant_id: UUID, actor: UUID) -> bool:
    """Whether ``actor`` may merge their own record: only a super administrator,
    and only while nobody else may merge."""
    return not any(
        one.id != actor for one in holders(db, tenant_id, MERGE_RIGHT)
    ) and is_super_administrator(db, tenant_id, actor)


def companies_of_contact(
    db: Session, tenant_id: UUID, person_id: UUID
) -> tuple[UUID, ...]:
    """The companies this person is an active contact of."""
    return tuple(
        db.scalars(
            sa.select(CompanyContact.company_party_id).where(
                CompanyContact.tenant_id == tenant_id,
                CompanyContact.person_party_id == person_id,
                CompanyContact.active.is_(True),
            )
        )
    )


def merge(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    keep_id: UUID,
    drop_id: UUID,
    reason: str,
) -> UUID:
    """Move everything that points at ``drop_id`` to ``keep_id``. Nothing is
    deleted: the dropped party stays, switched off, and the merge is kept. It
    cannot be undone. Refused when anything would have to be guessed."""
    tenant_id = scope.tenant_id
    if not can(MERGE_RIGHT):
        raise PartyChangeRefused((MERGE_RIGHT,))
    if keep_id == drop_id or not reason.strip():
        raise PartyInvariantError("name two different parties and the reason")
    own = actor in (keep_id, drop_id)
    if own and not may_merge_own(db, tenant_id, actor):
        raise PartyMergeRefused(OWN_MERGE)
    held = {
        party_id: openers.locked_party(db, tenant_id, party_id)
        for party_id in sorted((keep_id, drop_id))
    }
    keep, drop = held[keep_id], held[drop_id]
    if keep.party_type != drop.party_type:
        raise PartyInvariantError("a person and a company are never one")
    if not (keep.is_active and drop.is_active):
        raise PartyInvariantError("one of them is switched off or already merged")
    if drop.email is not None:
        raise PartyInvariantError("a user with a sign-in address is not merged away")
    openers.remember(db, tenant_id)
    if missing := openers.missing_to_merge(db, tenant_id, (keep_id, drop_id), can):
        raise PartyChangeRefused(tuple(missing))
    if db.scalar(
        sa.select(PartyMembership.id)
        .where(
            PartyMembership.tenant_id == tenant_id,
            sa.or_(
                PartyMembership.person_party_id == drop_id,
                PartyMembership.organization_party_id == drop_id,
            ),
        )
        .limit(1)
    ):
        raise PartyInvariantError("end and remake its memberships first")
    # ended records of a module that is not loaded would be left behind
    for kept, _ in openers.unloaded(db, tenant_id):
        table = openers.table_of(kept)
        if db.execute(
            sa.select(table.c.id)
            .where(
                table.c.tenant_id == tenant_id,
                table.c[kept.party_column] == drop_id,
            )
            .limit(1)
        ).first():
            raise PartyChangeRefused(("module not loaded",))
    moved: dict[str, int] = {}
    changed: dict[str, list[str]] = {}

    def keep_ids(key: str, ids: list[str]) -> None:
        if ids:
            changed.setdefault(key, []).extend(ids)

    # said in the merge's own line: a sign-in never moves or ends unseen
    signs_in = sorted(
        db.scalars(
            sa.select(PortalAccess.audience).where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.party_id == drop_id,
                PortalAccess.is_active.is_(True),
            )
        )
    )
    try:
        with conflict_savepoint(db):
            openers.notify_changed(db, tenant_id, drop_id)
            # asked before a hook ends anything, said after their own words
            lacked = access_in_the_way(db, tenant_id, keep_id, drop_id)
            for key, ids in openers.notify_merged(
                db, tenant_id, keep_id, drop_id
            ).items():
                keep_ids(key, ids)
            # also without Customers: holds and what was withdrawn go over
            for key, ids in portal_auth.merge_access(
                db, tenant_id=tenant_id, keep_id=keep_id, drop_id=drop_id
            ).items():
                keep_ids(key, ids)
            if lacked:
                raise PartyAccessHeld([f"{sort} ({n})" for sort, n in lacked])
            # after the hooks, which have their own words; before anything moves
            if held := party_held.holding(
                db, tenant_id=tenant_id, party_id=drop_id, merging=True
            ):
                raise PartyStillHeld(held)
            keep_ids(
                "filled mod_party.party_identity",
                move_identity(db, tenant_id, keep_id=keep_id, drop_id=drop_id),
            )
            for opener in openers.loaded_openers().values():
                ids = _move_opener(db, tenant_id, opener, keep_id, drop_id)
                moved[opener.code] = len(ids)
                keep_ids(
                    f"moved {opener.schema}.{opener.table}.{opener.party_column}", ids
                )
            opened = {
                (o.schema, o.table, o.party_column)
                for o in openers.loaded_openers().values()
            }
            for schema, table, column, said in party_held.movable():
                if (schema, table, column) not in opened:
                    ids = _move_column(
                        db,
                        tenant_id,
                        openers.class_of(schema, table),
                        column,
                        keep_id,
                        drop_id,
                        said,
                    )
                    moved[f"{table}.{column}"] = len(ids)
                    keep_ids(f"moved {schema or 'public'}.{table}.{column}", ids)
            for key, ids in _move_points(db, tenant_id, keep_id, drop_id).items():
                keep_ids(key, ids)
            for key, ids in _move_roles(db, tenant_id, keep_id, drop_id).items():
                keep_ids(key, ids)
            references = (
                PartyExternalReference.tenant_id == tenant_id,
                PartyExternalReference.party_id == drop_id,
            )
            keep_ids(
                "moved mod_party.party_external_references.party_id",
                [
                    str(one)
                    for one in db.scalars(
                        sa.select(PartyExternalReference.id).where(*references)
                    )
                ],
            )
            db.execute(
                sa.update(PartyExternalReference)
                .where(*references)
                .values(party_id=keep_id)
            )
            drop.is_active = False
            record = PartyMerge(
                tenant_id=tenant_id,
                kept_party_id=keep_id,
                merged_party_id=drop_id,
                merged_by=actor,
                reason=reason.strip(),
                moved_rows=changed,
            )
            db.add(record)
            db.flush()
            # what moved over now shows the name of the one that stays
            openers.notify_renamed(db, tenant_id, keep_id)
            for party_id in (keep_id, drop_id):
                _audit(
                    db,
                    tenant_id,
                    actor,
                    AUDIT_MERGE,
                    party_id,
                    {
                        "kept": str(keep_id),
                        "merged": str(drop_id),
                        "moved": moved,
                        "signs_in": signs_in,
                        # said in the history: the presser was one of the two
                        **({"own_record": True} if own else {}),
                    },
                )
    except IntegrityError as clash:  # both hold what only one may
        raise PartyMergeRefused(TWICE) from clash
    return record.id


def _can_act(db: Session, tenant_id: UUID, party: Party) -> bool:
    """An address, a sign-in, or a role: anything by which they act. Retiring
    or bringing back never touches those; the access page does."""
    if party.email is not None:
        return True
    for model, only in (
        (ExternalIdentityBinding, ExternalIdentityBinding.is_active.is_(True)),
        (PortalAccess, PortalAccess.is_active.is_(True)),
        (PartyRoleGrant, sa.true()),
        (UserCredential, sa.true()),
    ):
        if db.scalar(
            sa.select(model.id)
            .where(model.tenant_id == tenant_id, model.party_id == party.id, only)
            .limit(1)
        ):
            return True
    return False


def _end_own_keys(db: Session, tenant_id: UUID, party_id: UUID) -> int:
    """The keys they made as their own end for good: bringing them back revives
    none. A key for a connection between apps is the connection's, not theirs."""
    ended = db.execute(
        sa.update(MachineCredential)
        .where(
            MachineCredential.tenant_id == tenant_id,
            MachineCredential.made_by_party_id == party_id,
            MachineCredential.revoked_at.is_(None),
            MachineCredential.source_application.is_distinct_from(
                CONNECTION_KEY_APPLICATION
            ),
        )
        .values(revoked_at=datetime.now(UTC), is_active=False)
        .execution_options(synchronize_session=False)
    )
    return ended.rowcount


def _switch(
    db: Session,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
    *,
    on: bool,
) -> None:
    tenant_id = scope.tenant_id
    if not can(RETIRE_RIGHT):
        raise PartyChangeRefused((RETIRE_RIGHT,))
    if actor == party_id:
        raise PartyRetireRefused(NOT_YOURSELF)
    try:
        lock_parties(db, tenant_id=tenant_id, party_ids=(party_id,))
    except IdentityAdminRefusal:
        raise PartyNotFound("this person or company was not found") from None
    party = openers.locked_party(db, tenant_id, party_id)
    if party.is_active is on:
        raise PartyInvariantError("it is so already")
    if _can_act(db, tenant_id, party):
        raise PartyRetireRefused(SIGNS_IN)
    if on and db.scalar(
        sa.select(PartyMerge.id).where(
            PartyMerge.tenant_id == tenant_id, PartyMerge.merged_party_id == party_id
        )
    ):
        raise PartyInvariantError("merged into another: it stays merged")
    if not on:
        openers.remember(db, tenant_id)
        held = party_held.holding(db, tenant_id=tenant_id, party_id=party_id)
        if held := held + openers.standing_for_retire(db, tenant_id, party_id):
            raise PartyStillHeld(held)
    try:
        set_party_active(db, tenant_id=tenant_id, party_id=party_id, active=on)
    except IdentityAdminRefusal as refused:
        raise PartyInvariantError(str(refused)) from None
    said = {} if on else {"keys_ended": _end_own_keys(db, tenant_id, party_id)}
    openers.notify_changed(db, tenant_id, party_id)
    action = AUDIT_BRING_BACK if on else AUDIT_RETIRE
    _audit(db, tenant_id, actor, action, party_id, said)


def retire(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
) -> None:
    """Switch off a person or company nothing holds any more. Nothing is
    removed, and `bring_back` undoes it."""
    _switch(db, scope, can, actor, party_id, on=False)


def bring_back(
    db: Session,
    *,
    scope: TenantScope,
    can: Callable[[str], bool],
    actor: UUID,
    party_id: UUID,
) -> None:
    """Switch a retired one on again. It opens no sign-in: one who has any way
    to act is left to the access page. A merged one stays merged."""
    _switch(db, scope, can, actor, party_id, on=True)


def _move_opener(
    db: Session, tenant_id: UUID, opener: Any, keep_id: UUID, drop_id: UUID
) -> list[str]:
    model = openers.class_of(opener.schema, opener.table)
    return _move_column(db, tenant_id, model, opener.party_column, keep_id, drop_id)


def _move_column(
    db: Session,
    tenant_id: UUID,
    model: Any,
    name: str,
    keep_id: UUID,
    drop_id: UUID,
    said: party_held.Says | None = None,
) -> list[str]:
    """Move a module's records, each through its own class: a recorded table
    refuses a write the record of changes does not see. ``said`` may move only
    some, and leave what the kept one already has. Returns the ids moved."""
    column = getattr(model, name)
    text = isinstance(column.type, sa.String)
    old, new = (str(drop_id), str(keep_id)) if text else (drop_id, keep_id)
    where = [model.tenant_id == tenant_id, column == old]
    if said is not None and said.in_merge:
        where.append(sa.text(f"({said.in_merge})"))
    rows = db.scalars(
        sa.select(model).where(*where).order_by(model.id).with_for_update()
    ).all()
    moved: list[str] = []
    for row in rows:
        one = str(row.id)
        if said is None or not said.keeps_one:
            setattr(row, name, new)
            moved.append(one)
            continue
        try:
            with conflict_savepoint(db):
                setattr(row, name, new)
                db.flush()
            moved.append(one)
        except IntegrityError:
            db.expire(row)  # the kept one has it: this one stays as history
    db.flush()
    return moved


def _in_use_over(gone: PartyContactPoint, stays: PartyContactPoint) -> bool:
    """Whether the way both records have is in use only on the one merged away:
    ended, or only claimed while the other is not, on the one that stays."""
    return gone.is_active and (
        not stays.is_active
        or (
            stays.verification_status == CLAIMED and gone.verification_status != CLAIMED
        )
    )


def _move_points(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> dict[str, list[str]]:
    def of(party_id: UUID) -> list[PartyContactPoint]:
        return list(
            db.scalars(
                sa.select(PartyContactPoint).where(
                    PartyContactPoint.tenant_id == tenant_id,
                    PartyContactPoint.party_id == party_id,
                )
            )
        )

    kept, dropped = of(keep_id), of(drop_id)
    declined = _carry_no(db, tenant_id, kept, dropped)
    values = {(p.channel_type, p.normalized_value, p.scope_key): p for p in kept}
    mains = {(p.channel_type, p.scope_key) for p in kept if p.is_primary}
    moved: list[str] = []
    demoted: list[str] = []
    unconfirmed: list[str] = []
    again: list[tuple[PartyContactPoint, PartyContactPoint]] = []
    for point in dropped:
        key = (point.channel_type, point.normalized_value, point.scope_key)
        if stays := values.get(key):
            if _in_use_over(point, stays):
                again.append((stays, point))
            continue  # stays with the merged party, as history
        if (point.channel_type, point.scope_key) in mains:
            if point.is_primary:
                demoted.append(str(point.id))
            point.is_primary = False
        point.party_id = keep_id
        moved.append(str(point.id))
        # one person's say that two records are one confirms no address: codes
        # for papers go there only after it is confirmed again
        if point.verification_source in (BY_CUSTOMER, BY_EMPLOYER):
            unconfirmed.append(str(point.id))
            point.verification_source, point.verified_at = None, None
            point.verification_status = ContactVerificationStatus.UNVERIFIED.value
    revived: list[str] = []
    unsaid: list[str] = []
    for stays, gone in again:
        # D-1695: the number the person uses now is not lost with the old record
        main = (stays.is_primary or gone.is_primary) and not any(
            p is not stays
            and p.is_primary
            and p.is_active
            and (p.channel_type, p.scope_key) == (stays.channel_type, stays.scope_key)
            for p in (*kept, *(d for d in dropped if d.party_id == keep_id))
        )
        if stays.is_primary and not main:
            demoted.append(str(stays.id))
        # D-1708: a yes that did not count must not begin to because two
        # records are one
        if forget_uncounted_yes(stays, source="merge"):
            unsaid.append(str(stays.id))
        stays.is_primary, stays.is_active = main, True
        if stays.verification_source in (BY_CUSTOMER, BY_EMPLOYER):
            unconfirmed.append(str(stays.id))
        stays.verification_source, stays.verified_at = None, None
        # claimed only where the way in use was claimed too: never opens more
        stays.verification_status = (
            CLAIMED
            if gone.verification_status == CLAIMED
            else ContactVerificationStatus.UNVERIFIED.value
        )
        revived.append(str(stays.id))
    db.flush()
    return {
        "brought into use mod_party.party_contact_points": revived,
        "moved mod_party.party_contact_points.party_id": moved,
        "demoted mod_party.party_contact_points.is_primary": demoted,
        "unconfirmed mod_party.party_contact_points": unconfirmed,
        "declined mod_party.party_contact_points": declined,
        "unsaid mod_party.party_contact_points": unsaid,
    }


def _carry_no(
    db: Session,
    tenant_id: UUID,
    kept: list[PartyContactPoint],
    dropped: list[PartyContactPoint],
) -> list[str]:
    """The two are one person now: on a channel where one record said "no" to
    offers, every "yes" of the OTHER record becomes "no". A record's own two
    answers stay as they are. The ids changed."""
    no, yes = ContactConsentStatus.OPTED_OUT, ContactConsentStatus.OPTED_IN
    # both said before anything is written: one's new "no" answers nothing
    said = []
    for one, other in ((kept, dropped), (dropped, kept)):
        refused = {p.channel_type for p in one if p.consent_status == no.value}
        if "phone" in refused:  # it counts wherever the address is a number
            refused |= set(_phone_kinds())
        said.append((refused, other))
    now, changed = datetime.now(UTC), []
    for channels_refused, points in said:
        for point in points:
            if point.channel_type in channels_refused and (
                point.consent_status == yes.value
            ):
                set_contact_consent(
                    db,
                    scope=TenantScope(tenant_id),
                    contact_point_id=point.id,
                    status=no,
                    source="merge",
                    occurred_at=now,
                )
                changed.append(str(point.id))
    return changed


def _move_roles(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> dict[str, list[str]]:
    def of(party_id: UUID) -> list[PartyRole]:
        return list(
            db.scalars(
                sa.select(PartyRole).where(
                    PartyRole.tenant_id == tenant_id, PartyRole.party_id == party_id
                )
            )
        )

    held = {(r.role_type, r.role_key) for r in of(keep_id)}
    moved: list[str] = []
    ended: list[str] = []
    for role in of(drop_id):
        if (role.role_type, role.role_key) in held:
            if role.status != "ended":
                ended.append(str(role.id))
            role.status = "ended"
        else:
            role.party_id = keep_id
            moved.append(str(role.id))
    db.flush()
    return {
        "moved mod_party.party_roles.party_id": moved,
        "ended mod_party.party_roles": ended,
    }


def access_in_the_way(
    db: Session, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> list[tuple[str, int]]:
    """What the merged person may sign in to or see and the kept one may not:
    by sort and number, never a record's name."""
    portals = portal_auth.access_lacked(
        db, tenant_id=tenant_id, keep_id=keep_id, drop_id=drop_id
    )
    return [
        *((f"portal sign-in, {audience}", 1) for audience in portals),
        *openers.access_lacked(db, tenant_id, keep_id, drop_id),
    ]


def what_was_merged(
    db: Session, tenant_id: UUID, merged_party_id: UUID
) -> dict[str, list[str]]:
    """The ids the merge of this one changed, per column. Empty for a merge made
    before they were kept."""
    found = db.scalar(
        sa.select(PartyMerge.moved_rows).where(
            PartyMerge.tenant_id == tenant_id,
            PartyMerge.merged_party_id == merged_party_id,
        )
    )
    return dict(found or {})


__all__ = [
    "address_holders",
    "AUDIT_BRING_BACK",
    "AUDIT_CONTACT",
    "AUDIT_CREATE",
    "AUDIT_MERGE",
    "AUDIT_RETIRE",
    "BY_CUSTOMER",
    "BY_EMPLOYER",
    "BY_STAFF",
    "CLAIMED",
    "MERGE_RIGHT",
    "RETIRE_RIGHT",
    "UNNAMED",
    "access_in_the_way",
    "what_was_merged",
    "agree_to_marketing",
    "agreed_addresses",
    "primary_contacts",
    "bring_back",
    "withdrew_marketing",
    "NewCompany",
    "NewPerson",
    "Reach",
    "add_contact_value",
    "change_contact_value",
    "confirm_contact_value",
    "mark_claimed",
    "existing_party",
    "find_doubles",
    "insert_company",
    "LeftOut",
    "left_out_of_offers",
    "make_company",
    "make_person",
    "may_merge_own",
    "merge",
    "normalised",
    "rename_person",
    "set_name",
]
