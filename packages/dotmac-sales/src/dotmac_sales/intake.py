"""Somebody outside asks: one command, whether it came by a form, the inbox or
the API.

``capture_enquiry`` keeps what was asked with its source and consent. The same
person (by e-mail or phone) has one open lead; a new one is opened otherwise.
What an outsider typed never changes a person already known, and an opt-out is
never overwritten. The same submission twice is one enquiry.

The list's own create form, its API and its import are this command: no page is
written for it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import channels
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import person_asking, running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent import suppression_reason
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Use,
    choice,
    existing,
    flag,
    kept,
    kind,
    link,
    link_outside,
    moment,
    none,
    reference,
    shown_to,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    TabSpec,
)
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.needs import company_needs, needs_of
from dotmac_kernel.record_follow_ups import follow_up
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    ContactConsentStatus,
    NewPerson,
    Reach,
    address_holders,
    make_person,
    merged_into,
    normalised,
    receives_offers,
    say_yes,
    ways_seen,
)
from dotmac_party.models import PartyContactPoint
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from dotmac_sales import answered, coverage
from dotmac_sales.contracts import ChoiceOutcome, LeadStatus

# declares the kind "lead", which an enquiry links to
from dotmac_sales.definitions import RESOURCES as _LEADS_AND_ORDERS
from dotmac_sales.definitions import customer_people
from dotmac_sales.models import (
    FormSaid,
    Lead,
    LeadEnquiry,
    LeadFieldMatch,
    LeadFormAnswer,
    LeadSource,
    MatchedField,
    Quote,
    YesNotAsked,
)
from dotmac_sales.settings import CONFIRM_EVERY_YES, LEAD_DEDUP

__all__ = [
    "ADVERT_CAMPAIGN_POINT",
    "ALL_RESOURCES",
    "CHAT_ADVERT_POINT",
    "CHAT_CONTACT_POINT",
    "ENQUIRY",
    "FIELD_MATCH",
    "LINK_CAMPAIGN_POINT",
    "REFERRAL_CAPTURE_POINT",
    "REFERRAL_GOOD_POINT",
    "REPLY_CAMPAIGN_POINT",
    "RUNNING_CAMPAIGNS_POINT",
    "FormReceived",
    "YesNotAsked",
    "capture_enquiry",
    "normalised",
]

#: ``Partner(code, fn)``; ``fn(db, tenant_id, conversation_ref) -> str``: the
#: advert a chat started from, empty for none. The inbox answers.
CHAT_ADVERT_POINT: Final = "sales.chat_advert"
#: ``Partner(code, fn)``; ``fn(db, tenant_id, platform_ref) -> campaign id``: the
#: campaign an advert (or a platform's campaign) belongs to. Campaigns answers.
ADVERT_CAMPAIGN_POINT: Final = "sales.advert_campaign"
#: ``Partner(code, fn)``; ``fn(db, tenant_id, conversation_ref) -> (channel,
#: address, when they last wrote)``, or None. The inbox answers.
CHAT_CONTACT_POINT: Final = "sales.chat_contact"
#: ``Partner(code, fn)``; ``fn(db, tenant_id, channel, address, at) -> campaign
#: id``: the campaign whose mailing the writer got lately. Campaigns answers.
REPLY_CAMPAIGN_POINT: Final = "sales.reply_campaign"


#: ``Partner(code, fn)``; ``fn(db, tenant_id, code) -> campaign id``: the
#: campaign a link's code stands for. Campaigns answers; nobody: the code is
#: kept as it came.
LINK_CAMPAIGN_POINT: Final = "sales.link_campaign"
#: ``Partner(code, fn)``; ``fn(db, tenant_id) -> [(id, name)]``: the campaigns
#: running now.
RUNNING_CAMPAIGNS_POINT: Final = "sales.running_campaigns"


#: ``Partner(code, fn)``; ``fn(db, tenant_id, code, person_id, enquiry_id)``:
#: who keeps referrals is told of a code typed. Nobody: no code is asked.
REFERRAL_CAPTURE_POINT: Final = "sales.referral_capture"
#: ``Partner(code, fn)``; ``fn(db, tenant_id, code, at) -> bool``: the code was
#: good that day. Referrals answers; nobody: nothing is said of a code.
REFERRAL_GOOD_POINT: Final = "sales.referral_good"


def _asked(point: str) -> tuple[Any, ...]:
    try:
        return tuple(one.target for one in active_contributions(point))  # type: ignore[attr-defined]
    except ContributionError:
        return ()


_WHO: Final = T("sales.enquiry.who", "Give a name, and an e-mail or a phone number")
_WHERE: Final = T("sales.enquiry.where", "Choose the area")
_NO_REACH: Final = T(
    "sales.enquiry.no_reach",
    "We have no e-mail or phone number for you. Add one under your details.",
)
_PORTAL: Final = "portal"
_SOURCE: Final = "staff"
#: Told of an enquiry just kept: ``(db, tenant_id, enquiry id, lead)``.
TAKEN: Final[list[Callable[[Session, UUID, UUID, Lead], None]]] = []
#: Told of a stranger's yes that isn't counted yet: ``(db, tenant_id, enquiry id,
#: [(channel, address)])``. Never an address somebody said no from.
YES_ASKED: Final[list[Callable[..., None]]] = []


def _person(db: Session, tenant_id: UUID, reach: list[tuple[str, str]]) -> UUID | None:
    """The person already known by one of these, the oldest if several. Never
    by name, never by one they no longer have (D-1600)."""
    for _channel, value in reach:
        found = db.scalar(
            select(Party.id)
            .where(
                Party.tenant_id == tenant_id,
                # only claimed for them: it doesn't say who is asking
                Party.id.in_(address_holders(tenant_id, value, proved_only=True)),
                Party.party_type == PartyType.person,
                Party.is_active.is_(True),
            )
            .order_by(Party.created_at, Party.id)
            .limit(1)
        )
        if found is not None:
            return merged_into(db, tenant_id, found)
    return None


@dataclass(frozen=True, slots=True)
class Address:
    """Where an enquiry is from, and what coverage answered."""

    place_id: UUID
    street: str | None
    latitude: Decimal | None
    longitude: Decimal | None
    answer: str


def _give_address(db: Session, lead_id: UUID, address: Address, on: date) -> None:
    """The lead takes it where it has none yet: whoever writes under somebody
    else's address changes nothing already kept."""
    lead = db.get(Lead, lead_id)
    if lead is None or lead.installation_place_id is not None:
        return
    lead.installation_place_id = address.place_id
    lead.installation_place = address.street or lead.installation_place
    lead.installation_latitude = address.latitude
    lead.installation_longitude = address.longitude
    lead.coverage_answer = address.answer
    lead.coverage_asked_on = on


@dataclass(frozen=True, slots=True)
class Origin:
    """What a link or a lead form said about where an enquiry came from."""

    campaign_code: str = ""
    advert_ref: str = ""
    page_ref: str = ""


@dataclass(frozen=True, slots=True)
class FormReceived:
    """Which platform form an enquiry came in by."""

    form_ref: str = ""
    form_name: str = ""
    connection_id: UUID | None = None
    connection_name: str = ""
    platform_campaign_ref: str = ""


def _origin_columns(db: Session, tenant_id: UUID, origin: Origin) -> dict[str, Any]:
    code = origin.campaign_code.strip()[:80]
    found = None
    if code:
        for campaign_of in _asked(LINK_CAMPAIGN_POINT):
            found = found or campaign_of(db, tenant_id, code)
    return {
        "campaign_code": code or None,
        "campaign_id": found,
        "advert_ref": origin.advert_ref.strip()[:240] or None,
        "page_ref": origin.page_ref.strip()[:500] or None,
    }


def _campaign_of_advert(db: Session, tenant_id: UUID, *refs: str) -> UUID | None:
    """The campaign the advert, else the platform's campaign, belongs to."""
    for ref in (one.strip() for one in refs):
        if not ref:
            continue
        for ask in _asked(ADVERT_CAMPAIGN_POINT):
            found = ask(db, tenant_id, ref)
            if found is not None:
                return found
    return None


def _customers_reached(
    db: Session, tenant_id: UUID, reach: list[tuple[str, str]]
) -> set[str]:
    """Which of these addresses already belong to a customer."""
    ways = ways_seen(tenant_id).subquery()
    return set(
        db.scalars(
            select(ways.c.value).where(
                ways.c.value.in_([v for _, v in reach]),
                ways.c.party_id.in_(customer_people(tenant_id)),
            )
        )
    )


def said_no(db: Session, tenant_id: UUID, reach: list[tuple[str, str]]) -> set[str]:
    """Which of these addresses somebody already said no from: on any record,
    also one no longer in use, or by a stop pressed in a message."""
    said = set(
        db.scalars(
            select(PartyContactPoint.normalized_value).where(
                PartyContactPoint.tenant_id == tenant_id,
                PartyContactPoint.normalized_value.in_([v for _, v in reach]),
                PartyContactPoint.consent_status
                == ContactConsentStatus.OPTED_OUT.value,
            )
        )
    )
    said.update(
        value
        for channel, value in reach
        if suppression_reason(
            db,
            tenant_id,
            channel="sms" if channel == "phone" else channel,
            address=value,
            category="marketing",
        )
    )
    return said


def _contradicts(
    db: Session, tenant_id: UUID, party_id: UUID, reach: list[tuple[str, str]]
) -> bool:
    """A phone or e-mail given that is none of those this person has."""
    held: dict[str, set[str]] = {}
    ways = ways_seen(tenant_id).subquery()
    for channel, value in db.execute(
        select(ways.c.channel, ways.c.value).where(ways.c.party_id == party_id)
    ):
        held.setdefault(channel, set()).add(value)
    return any(
        channel in held and value not in held[channel] for channel, value in reach
    )


def _asked_for(tenant_id: UUID, customer_id: UUID | None) -> list[Any]:
    """One lead is for one customer, or for the person alone: the condition that
    a lead holds only enquiries for ``customer_id``."""
    same = (
        LeadEnquiry.tenant_id == tenant_id,
        LeadEnquiry.lead_id == Lead.id,
    )
    found: list[Any] = [
        ~exists().where(*same, LeadEnquiry.customer_id.is_distinct_from(customer_id))
    ]
    if customer_id is not None:
        found.append(exists().where(*same, LeadEnquiry.customer_id == customer_id))
    return found


def _open_lead(
    db: Session, tenant_id: UUID, reach: list[tuple[str, str]]
) -> tuple[UUID, UUID] | None:
    """``(lead id, person id)`` of the newest open lead without a customer of a
    person reached at one of these. Never by name, never by an address only
    claimed for them, never where the other address given is not theirs."""
    for _channel, value in reach:
        found = db.execute(
            select(Lead.id, Lead.party_id)
            .where(
                Lead.tenant_id == tenant_id,
                # only claimed for them: a person puts such two together
                Lead.party_id.in_(address_holders(tenant_id, value, proved_only=True)),
                Lead.status.notin_((LeadStatus.WON, LeadStatus.LOST)),
                Lead.party_id.not_in(customer_people(tenant_id)),
                *_asked_for(tenant_id, None),
            )
            .order_by(Lead.created_at.desc(), Lead.id)
        ).all()
        for lead_id, party_id in found:
            if not _contradicts(db, tenant_id, party_id, reach):
                return lead_id, party_id
    return None


def _sends_to_a_number(channel: str) -> bool:
    listed = channels.find(channel)
    return listed is not None and listed.address == channels.PHONE


def capture_enquiry(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    enquiry_id: UUID,
    name: str,
    email: str,
    phone: str,
    message: str,
    method: str,
    source_kind: str,
    source_ref: str,
    consent_how: str,
    received_at: datetime,
    #: when the yes is recorded, where the enquiry is older than now
    consent_at: datetime | None = None,
    actor_type: str = "user",
    conversation_ref: str | None = None,
    address: Address | None = None,
    origin: Origin | None = None,
    form: FormReceived | None = None,
    consent_channels: tuple[str, ...] | None = None,
    lead_source: str = "",
    street: str = "",
    person_id: UUID | None = None,
    customer_id: UUID | None = None,
    area_said: str | None = None,
    may_ask_yes: bool = True,
    heard_source_id: UUID | None = None,
    heard_campaign_id: UUID | None = None,
    #: the campaign of the mailing being replied to; counted only where no
    #: code, advert or heard campaign says which
    replied_campaign_id: UUID | None = None,
    referral_code: str = "",
) -> UUID:
    """The enquiry's id: the one already kept when this submission came before.
    Raises ``ValueError`` without a name and a way to reach them."""
    source_ref = source_ref.strip() or str(enquiry_id)
    kept = db.scalar(
        select(LeadEnquiry.id).where(
            LeadEnquiry.tenant_id == tenant_id,
            LeadEnquiry.method == method,
            LeadEnquiry.source_kind == source_kind,
            LeadEnquiry.source_ref == source_ref,
        )
    )
    if kept is not None:
        return kept
    name = " ".join(name.split())
    reach = [
        (channel, normalised(channel, value))
        for channel, value in (("email", email), ("phone", phone))
        if value.strip()
    ]
    if not name or not reach:
        raise ValueError("an enquiry has a name and a way to reach them")
    scope = TenantScope(tenant_id)
    # a stranger proves nothing by typing an address: the public form never
    # writes on anybody already known; staff see who it may be and say so
    stranger = method in ("form", "lead_form") and actor_type == "system"
    # who asks is known where they signed in; else whoever has the address
    person = person_id or (None if stranger else _person(db, tenant_id, reach))
    dedup = resolve(db, LEAD_DEDUP, tenant_id=tenant_id)
    lead_id = None
    # a platform's lead form is a new entry on an open lead of whoever gave that
    # address, never where the address is a customer's: what it says writes over
    # nothing, and linking it to a customer is a person's press
    theirs = _customers_reached(db, tenant_id, reach) if stranger else set()
    if method == "lead_form" and dedup and not theirs:
        open_ = _open_lead(db, tenant_id, reach)
        if open_ is not None:
            lead_id, person = open_
    if person is None:
        first, _, last = name.partition(" ")
        person = make_person(
            db,
            scope=scope,
            can=lambda _right: False,
            actor=actor,
            actor_type=actor_type,
            person=NewPerson(
                first_name=first,
                last_name=last,
                reach=tuple(
                    Reach(channel, value)
                    for channel, value in (("email", email), ("phone", phone))
                    if value.strip()
                ),
                confirmed_new=True,
            ),
        )
    if lead_id is None and dedup:
        lead_id = db.scalar(
            select(Lead.id)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.party_id == person,
                Lead.status.notin_((LeadStatus.WON, LeadStatus.LOST)),
                *_asked_for(tenant_id, customer_id),
            )
            .order_by(Lead.created_at.desc())
            .limit(1)
        )
    # an advert's or a link's own reference wins over what somebody says
    advertised = bool(
        (origin and (origin.campaign_code.strip() or origin.advert_ref.strip()))
        or (form and form.platform_campaign_ref.strip())
    )
    if lead_id is None:
        lead_id = uuid4()
        told = None
        if heard_source_id is not None and not advertised and not lead_source:
            told = db.scalar(
                select(LeadSource).where(
                    LeadSource.tenant_id == tenant_id,
                    LeadSource.id == heard_source_id,
                )
            )
        label = db.scalar(select(Party.display_name).where(Party.id == person))
        db.add(
            Lead(
                id=lead_id,
                tenant_id=tenant_id,
                party_id=person,
                subject_kind="party",
                subject_opaque_id=str(person),
                subject_label=label,
                title=label,
                status=LeadStatus.NEW.value,
                source=(lead_source or (told and told.name) or source_kind)[:80],
                source_id=None if told is None else told.id,
                currency="",
                installation_place=street or None,
            )
        )
        db.flush()
    consent_how = consent_how.strip()
    # what a stranger's yes never touches: it stays on the enquiry and the lead
    # says so, and counts only once the address's owner confirms it
    refused = said_no(db, tenant_id, reach) if stranger else set()
    withheld = theirs | refused
    if stranger and resolve(db, CONFIRM_EVERY_YES, tenant_id=tenant_id):
        withheld = {value for _, value in reach}
    # what is said yes to. A yes is for the channel named; a number's channels
    # are those asked for by name
    asked: list[tuple[str, str]] = []
    for way, value in reach if consent_how else []:
        if consent_channels is None:
            named: tuple[str, ...] = (way,)
        elif way == "email":
            named = tuple(c for c in consent_channels if c == "email")
        else:
            named = tuple(c for c in consent_channels if c != "email")
        asked += [(channel, value) for channel in named]
    # on our public form a number is anybody's to type: a yes on a channel that
    # sends to a number counts only by the link sent there
    held_back = [
        (channel, value)
        for channel, value in asked
        if value in withheld or (method == "form" and _sends_to_a_number(channel))
    ]
    # one maker of a yes, Party's, for every channel
    for channel, value in asked:
        if (channel, value) not in held_back:
            say_yes(
                db,
                scope=scope,
                party_id=person,
                channel=channel,
                value=value,
                source=consent_how,
                at=consent_at or received_at,
            )
    said = origin or Origin()
    columns = _origin_columns(db, tenant_id, said)
    if columns["campaign_id"] is None:
        # a lead form carries no code: the advert says which campaign
        columns["campaign_id"] = _campaign_of_advert(
            db,
            tenant_id,
            said.advert_ref,
            "" if form is None else form.platform_campaign_ref,
        )
    if columns["campaign_id"] is None and not advertised:
        columns["campaign_id"] = heard_campaign_id or replied_campaign_id
    db.add(
        LeadEnquiry(
            id=enquiry_id,
            tenant_id=tenant_id,
            lead_id=lead_id,
            name=name,
            email=email.strip() or None,
            phone=phone.strip() or None,
            message=message.strip() or None,
            method=method,
            source_kind=source_kind,
            source_ref=source_ref,
            consent_how=consent_how or None,
            received_at=received_at,
            conversation_ref=conversation_ref,
            place_id=None if address is None else address.place_id,
            street=(street or None) if address is None else address.street,
            customer_id=customer_id,
            area_said=area_said,
            latitude=None if address is None else address.latitude,
            longitude=None if address is None else address.longitude,
            coverage_answer=None if address is None else address.answer,
            **columns,
            heard_source_id=heard_source_id,
            heard_campaign_id=heard_campaign_id,
            referral_code=referral_code.strip()[:40] or None,
            **(
                {}
                if form is None
                else {
                    "form_ref": form.form_ref[:120] or None,
                    "form_name": form.form_name[:200] or None,
                    "connection_id": form.connection_id,
                    "connection_name": form.connection_name[:200] or None,
                    "platform_campaign_ref": form.platform_campaign_ref[:120] or None,
                }
            ),
        )
    )
    if address is not None:
        _give_address(db, lead_id, address, company_day(db, tenant_id, received_at))
    db.flush()
    _referred(db, tenant_id, enquiry_id, lead_id, referral_code)
    for tell in TAKEN:
        tell(db, tenant_id, enquiry_id, db.get(Lead, lead_id))
    unconfirmed = [pair for pair in held_back if pair[1] not in refused]
    if unconfirmed:
        for ask in YES_ASKED:
            ask(db, tenant_id, enquiry_id, unconfirmed, may=may_ask_yes)
    return enquiry_id


def _referred(
    db: Session, tenant_id: UUID, enquiry_id: UUID, lead_id: UUID, code: str
) -> None:
    """Who brought a newcomer, told to whoever keeps referrals. The enquiry
    stands whatever happens there."""
    keepers = _asked(REFERRAL_CAPTURE_POINT)
    if not code.strip() or not keepers:
        return
    person = db.scalar(
        select(Lead.party_id).where(
            Lead.tenant_id == tenant_id,
            Lead.id == lead_id,
            Lead.party_id.not_in(customer_people(tenant_id)),
        )
    )
    if person is None:
        return
    for heard in keepers:
        follow_up(
            db,
            tenant_id,
            "sales.referral",
            partial(heard, db, tenant_id, code, person, enquiry_id),
            record_id=enquiry_id,
        )


def _replied_to(db: Session, tenant_id: UUID, conversation_ref: str) -> UUID | None:
    """The campaign of the mailing this conversation's writer got lately."""
    for who in _asked(CHAT_CONTACT_POINT):
        writer = who(db, tenant_id, conversation_ref)
        if writer is None:
            continue
        for ask in _asked(REPLY_CAMPAIGN_POINT):
            # as of when they last wrote: that is the message replying
            found = ask(db, tenant_id, *writer)
            if found is not None:
                return found
    return None


def _id(value: str) -> UUID | None:
    return UUID(value) if value else None


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    said = {key: str(values.get(key) or "") for key in values}
    conversation = str(values.get("conversation_ref") or "").strip()
    if conversation:
        # made from a conversation: once per conversation
        said["source_kind"] = "conversation"
        said["source_ref"] = conversation
    advert = said.get("advert_ref", "").strip()
    if conversation and not advert:
        for ask in _asked(CHAT_ADVERT_POINT):
            advert = advert or ask(ctx.db, ctx.tenant_id, conversation)
    # the enquiry's time is when the customer first wrote, not when the lead
    # was typed
    wrote = None
    if conversation:
        wrote = answered.said(ctx.db, ctx.tenant_id, conversation)[0]
    try:
        made = capture_enquiry(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(str(ctx.actor_id)),
            enquiry_id=record_id,
            name=said.get("name", ""),
            email=said.get("email", ""),
            phone=said.get("phone", ""),
            message=said.get("message", ""),
            method="inbox"
            if conversation
            else _SOURCE
            if not said.get("source_ref")
            else "integration",
            source_kind=said.get("source_kind", "").strip() or _SOURCE,
            source_ref=said.get("source_ref", ""),
            consent_how=said.get("consent_how", ""),
            received_at=ctx.now if wrote is None else min(wrote, ctx.now),
            consent_at=ctx.now,
            conversation_ref=conversation or None,
            origin=Origin(said.get("campaign_code", ""), advert),
            heard_source_id=_id(said.get("heard_source_id", "")),
            heard_campaign_id=_id(said.get("heard_campaign_id", "")),
            replied_campaign_id=None
            if not conversation
            else _replied_to(ctx.db, ctx.tenant_id, conversation),
            referral_code=said.get("referral_code", ""),
        )
    except ValueError:
        raise ActionRefused(_WHO) from None
    if wrote is not None:
        lead_id = ctx.db.scalar(
            select(LeadEnquiry.lead_id).where(
                LeadEnquiry.tenant_id == ctx.tenant_id, LeadEnquiry.id == made
            )
        )
        if lead_id is not None:
            answered.note(ctx.db, ctx.tenant_id, lead_id)
    return made


def _areas(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """Chosen by its words: the list of places isn't the customer's to read."""
    from dotmac_sales.public_places import places

    return tuple((said, said) for _, said in places(ctx.db, ctx.tenant_id))


def _asked_in_portal(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """A signed-in customer asks to be served at another address: coverage is
    asked there, and sales get an enquiry from that person on that customer."""
    from dotmac_sales.public_places import places

    area = str(values.get("area_said") or "")
    found_at = [ref for ref, said in places(ctx.db, ctx.tenant_id) if said == area]
    if not found_at:
        raise ActionRefused(_WHERE)
    place_id = UUID(found_at[0])
    person = UUID(str(ctx.actor_id))
    ways = ways_seen(ctx.tenant_id).subquery()
    reach = dict(
        ctx.db.execute(
            select(ways.c.channel, ways.c.value)
            .where(
                ways.c.party_id == person,
                ~ways.c.claimed,
                ways.c.channel.in_(("email", "phone")),
            )
            .order_by(ways.c.created_at.desc())
        ).all()
    )
    if not reach:
        raise ActionRefused(_NO_REACH)
    street = " ".join(str(values.get("street") or "").split())[:500] or None
    found = coverage.ask(ctx.db, ctx.tenant_id, place_id)
    return capture_enquiry(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor=person,
        enquiry_id=record_id,
        name=ctx.db.scalar(select(Party.display_name).where(Party.id == person)) or "",
        email=reach.get("email", ""),
        phone=reach.get("phone", ""),
        message=str(values.get("message") or ""),
        method=_PORTAL,
        source_kind=_PORTAL,
        source_ref="",
        # asking for service is no consent to marketing
        consent_how="",
        received_at=ctx.now,
        address=Address(
            place_id,
            street,
            None,
            None,
            coverage.UNKNOWN if found is None else found.reachable,
        ),
        person_id=person,
        customer_id=values.get("customer_id"),
        area_said=area,
    )


def made_from_conversation(
    db: Session, tenant_id: UUID, record_id: UUID, since: datetime | None
) -> bool:
    """For the inbox: a lead was asked from this conversation since then."""
    found = select(LeadEnquiry.id).where(
        LeadEnquiry.tenant_id == tenant_id,
        LeadEnquiry.conversation_ref == str(record_id),
    )
    if since is not None:
        found = found.where(LeadEnquiry.created_at > since)
    return db.scalar(found.limit(1)) is not None


_IN: Final = Use.LIST | Use.CREATE

existing(
    LeadEnquiry,
    kind(
        "lead_enquiry",
        "Lead enquiry",
        read="sales.lead_enquiry.read",
        change="sales.lead_enquiry.change",
        lifecycle=none("kept as it came"),
        ends=kept("what the person said and agreed to stays as evidence"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        never_from_file=(
            "It can record a person's consent to be written to: taken from what they "
            "filled in."
        ),
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "name",
                    "received_at",
                    "area_said",
                    "street",
                    "message",
                    "served",
                ),
                account="customer_id",
                creates=("area_said", "street", "message"),
                needs="requests",
                switches={"Customers ask for service at another address": ("create",)},
                named="Service at another address",
                area="service",
                title="street",
            ),
        ),
    ),
    # the list's create form, API and import are `_make`; nothing changes one
    forms=True,
    lead_id=link("lead", "Lead", uses=Use.LIST | Use.FILTER),
    name=text("Name", 200, uses=_IN | Use.SEARCH),
    email=text("E-mail", 320, uses=_IN | Use.SEARCH),
    phone=text("Phone", 60, uses=_IN | Use.SEARCH),
    message=text("What they ask", uses=Use.PAGE | Use.CREATE),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    ),
    area_said=text("Area", 500, uses=Use.PAGE),
    street=text("Street and house number", 500, uses=Use.PAGE),
    method=text("Came by", 60, uses=Use.LIST),
    source_kind=text("Source", 120, uses=_IN | Use.FILTER),
    source_ref=text("Source reference", 240, uses=Use.PAGE | Use.CREATE),
    consent_how=text("Agreed to marketing by", 120, uses=_IN),
    received_at=moment("Received", uses=Use.LIST),
    campaign_code=text("Campaign code", 80, uses=_IN | Use.FILTER),
    campaign_id=reference(
        "Campaign",
        why="the campaign the code stands for; campaigns may be absent",
        of="campaigns.marketing_campaign",
        uses=Use.LIST | Use.PAGE | Use.FILTER,
    ),
    advert_ref=text("Advert", 240, uses=_IN | Use.FILTER),
    page_ref=text("Came from page", 500, uses=Use.PAGE),
    conversation_ref=text("Conversation", 36, uses=Use.PAGE | Use.CREATE | Use.FILTER),
    form_ref=text("Form id", 120, uses=Use.PAGE | Use.FILTER),
    form_name=text("Form", 200, uses=Use.LIST | Use.FILTER),
    connection_name=text("Connection", 200, uses=Use.LIST | Use.FILTER),
    platform_campaign_ref=text("Platform campaign", 120, uses=Use.PAGE),
    choice_outcome=choice(
        "Order by plan choice", ChoiceOutcome, uses=Use.LIST | Use.FILTER | Use.PAGE
    ),
    heard_source_id=link(
        "lead_source", "How they heard of us", uses=Use.LIST | Use.PAGE | Use.CREATE
    ),
    heard_campaign_id=reference(
        "Campaign they heard of",
        why="what somebody said; campaigns may be absent",
        of="campaigns.marketing_campaign",
        only={"status": "active"},
        uses=Use.PAGE | Use.CREATE,
    ),
    referral_code=text("Referral code they gave", 40, uses=Use.PAGE | Use.CREATE),
    yes_not_asked=choice(
        "Not asked to confirm", YesNotAsked, uses=Use.LIST | Use.PAGE | Use.FILTER
    ),
)

existing(
    LeadFormAnswer,
    kind(
        "lead_form_answer",
        "Lead form answer",
        read="sales.lead_form_answer.read",
        change="sales.lead_form_answer.change",
        lifecycle=none("kept as it came"),
        ends=kept("part of its enquiry, which is kept"),
        sees=THROUGH_PARENT,
        parent="enquiry_id",
        line="position",
        numbered=True,
        title="label",
    ),
    enquiry_id=link("lead_enquiry", "Lead enquiry", uses=Use.LIST),
    position=whole("Line", uses=Use.LIST),
    sort=choice("Sort", FormSaid, uses=Use.LIST),
    field_name=text("Form's field", 200, uses=Use.LIST),
    label=text("Question or consent", 500, uses=Use.LIST),
    said=text("Answer or text shown", uses=Use.LIST),
    given=flag("Given", False, uses=Use.LIST),
    said_at=moment("When", uses=Use.LIST),
)

existing(
    LeadFieldMatch,
    kind(
        "lead_field_match",
        "Lead form field",
        read="sales.lead_field_match.read",
        change="sales.lead_field_match.change",
        lifecycle=none("changed or set to ignore"),
        ends=kept("a match is changed or set to ignore, so old leads stay readable"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="field_name",
    ),
    forms=True,
    form_ref=text(
        "Form id (empty: every form)",
        120,
        uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.FILTER,
    ),
    field_name=text(
        "The form's own field name",
        200,
        uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.SEARCH,
    ),
    ours=choice("Is our", MatchedField, uses=Use.LIST | Use.CREATE | Use.CHANGE),
)

FIELD_MATCH: Final = resource(LeadFieldMatch)


def _code_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """A code no campaign has is kept as it came and said to be unknown. The
    campaigns are asked at each reading: one made later clears the words."""
    asks = _asked(LINK_CAMPAIGN_POINT)
    if not asks:
        return {}
    rows = db.execute(
        select(LeadEnquiry.id, LeadEnquiry.campaign_code).where(
            LeadEnquiry.tenant_id == scope.tenant_id,
            LeadEnquiry.id.in_(ids),
            LeadEnquiry.campaign_code.is_not(None),
            LeadEnquiry.campaign_id.is_(None),
        )
    ).all()
    known = {
        code: any(of(db, scope.tenant_id, code) for of in asks)
        for code in {row[1] for row in rows}
    }
    return {row[0]: "Unknown code" for row in rows if not known[row[1]]}


def _to_confirm(scope: Any, value: str) -> Any:
    """Choices a person still has to settle: the draft quote is open."""
    if value != "yes":
        raise ValueError(value)
    return select(LeadEnquiry.id).where(
        LeadEnquiry.tenant_id == scope.tenant_id,
        LeadEnquiry.choice_outcome.in_(
            (ChoiceOutcome.PERSON.value, ChoiceOutcome.REFUSED.value)
        ),
        LeadEnquiry.choice_quote_id.in_(
            select(Quote.id).where(
                Quote.tenant_id == scope.tenant_id,
                Quote.status.in_(("draft", "sent")),
            )
        ),
    )


_TO_CONFIRM: Final = T("sales.tab.to_confirm", "Plan choices to confirm")


def _served_said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What coverage said, in the words the company lets an asker read."""
    from dotmac_sales.public_places import said_of

    return {
        key: said_of(db, scope.tenant_id, answer)
        for key, answer in db.execute(
            select(LeadEnquiry.id, LeadEnquiry.coverage_answer).where(
                LeadEnquiry.tenant_id == scope.tenant_id, LeadEnquiry.id.in_(ids)
            )
        )
    }


def _referral_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Staff are told of a code nobody has; whoever typed it is told nothing."""
    asks = _asked(REFERRAL_GOOD_POINT)
    if not asks:
        return {}
    typed = db.execute(
        select(
            LeadEnquiry.id, LeadEnquiry.referral_code, LeadEnquiry.received_at
        ).where(
            LeadEnquiry.tenant_id == scope.tenant_id,
            LeadEnquiry.id.in_(ids),
            LeadEnquiry.referral_code.is_not(None),
        )
    )
    return {
        enquiry: "Referral code not known"
        for enquiry, code, at in typed
        if not any(good(db, scope.tenant_id, code, at) for good in asks)
    }


#: The fields that say how somebody heard of the company.
SAID_BY: Final = frozenset({"heard_source_id", "heard_campaign_id", "referral_code"})
_HEARD_ONE: Final = T("sales.enquiry.heard.one", "Choose a source or a campaign")
_HEARD_ALREADY: Final = T(
    "sales.enquiry.heard.already", "How they heard of us is already filled in"
)


def heard_needed(db: Any, tenant_id: UUID) -> bool:
    """The company's own need of these fields."""
    company = company_needs(SimpleNamespace(db=db, tenant_id=tenant_id))
    return any(
        not (need.at or need.when or need.counts)
        and set(need.names) <= SAID_BY
        and set(need.names) != {"referral_code"}
        for need, _source in needs_of(LeadEnquiry.__kind__, company)
    )


def _heard_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Somebody who could not be asked (a platform's lead) stays "Not asked"
    where the company needs the answer, until staff fill it in."""
    if not heard_needed(db, scope.tenant_id):
        return {}
    return {
        row[0]: "Not asked"
        for row in db.execute(
            select(LeadEnquiry.id).where(
                LeadEnquiry.tenant_id == scope.tenant_id,
                LeadEnquiry.id.in_(ids),
                LeadEnquiry.heard_source_id.is_(None),
                LeadEnquiry.heard_campaign_id.is_(None),
                LeadEnquiry.referral_code.is_(None),
            )
        )
    }


def _say_heard(ctx: ListContext, record_id: str, values: Any) -> None:
    source = str(values.get("source") or "")
    campaign = str(values.get("campaign") or "")
    if not (source or campaign):
        raise ActionRefused(_HEARD_ONE)
    row = ctx.db.scalar(
        select(LeadEnquiry)
        .where(
            LeadEnquiry.tenant_id == ctx.tenant_id,
            LeadEnquiry.id == UUID(str(record_id)),
        )
        .with_for_update()
    )
    if row is None or row.heard_source_id or row.heard_campaign_id:
        raise ActionRefused(_HEARD_ALREADY)
    row.heard_source_id = UUID(source) if source else None
    row.heard_campaign_id = UUID(campaign) if campaign else None
    ctx.db.flush()


_ONLY_A_PERSON: Final = T("sales.enquiry.offers.person", "Only a person does this")
_SAY_HOW: Final = T("sales.enquiry.offers.how_needed", "Say how they agreed")
_NOT_CONNECTED: Final = T(
    "sales.enquiry.offers.not_connected", "That channel is not connected"
)
_NO_ADDRESS: Final = T(
    "sales.enquiry.offers.no_address",
    "This enquiry has no address for that channel",
)
_SAID_NO: Final = T(
    "sales.enquiry.offers.said_no", "They said no, or stopped, on this channel"
)
_NOT_COUNTED: Final = T(
    "sales.enquiry.offers.not_counted",
    "That address is not confirmed as this person's, so a yes would not count",
)


def _offer_channels(ctx: ListContext) -> list[tuple[str, str]]:
    """The connected channels that may carry offers to an address an enquiry
    has: read when asked."""
    found = {
        c.channel.code: c.channel.name
        for c in channels.offered(ctx.db, ctx.tenant_id, "marketing")
        if c.channel.address in (channels.EMAIL, channels.PHONE)
    }
    return list(found.items())


def _agreed_to_offers(ctx: ListContext, record_id: str, values: Any) -> None:
    # a person's own press: no job, no rule, no key of another application
    if running_job() is not None or person_asking(ctx.db) is None:
        raise ActionRefused(_ONLY_A_PERSON)
    how = str(values.get("how") or "").strip()
    if not how:
        raise ActionRefused(_SAY_HOW)
    channel = str(values.get("by") or "")
    if channel not in {code for code, _ in _offer_channels(ctx)}:
        raise ActionRefused(_NOT_CONNECTED)
    row = ctx.db.scalar(
        select(LeadEnquiry).where(
            LeadEnquiry.tenant_id == ctx.tenant_id,
            LeadEnquiry.id == UUID(str(record_id)),
        )
    )
    lead = None if row is None else ctx.db.get(Lead, row.lead_id)
    typed = (
        None if row is None else row.phone if _sends_to_a_number(channel) else row.email
    )
    if lead is None or not typed:
        raise ActionRefused(_NO_ADDRESS)
    address = normalised(channel, typed)
    if said_no(ctx.db, ctx.tenant_id, [(channel, address)]):
        raise ActionRefused(_SAID_NO)
    say_yes(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        party_id=lead.party_id,
        channel=channel,
        value=address,
        source=how[:120],
        at=ctx.now,
    )
    # never silently for nothing: refused, and what was written goes with it
    if not receives_offers(ctx.db, ctx.tenant_id, channel, address):
        raise ActionRefused(_NOT_COUNTED)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="sales.lead_enquiry.agreed_to_offers",
        entity_type="sales.lead_enquiry",
        entity_id=str(record_id),
        details={"channel": channel, "how": how[:120]},
    )


ENQUIRY: Final = resource(
    LeadEnquiry,
    lines=(resource(LeadFormAnswer),),
    create=_make,
    computed=(
        computed("code_note", "Campaign code check", _code_note),
        computed(
            "served",
            "Can we serve it",
            _served_said,
            label_id="sales.enquiry.served",
        ),
        computed("referral_note", "Referral code check", _referral_note),
        computed("heard_note", "How they heard: check", _heard_note),
    ),
    sent_by=_asked_in_portal,
    own_picks={"area_said": _areas},
    changes=False,
    refusals=(_WHO, _WHERE, _NO_REACH),
    saved_filters=(among("to_confirm", _to_confirm),),
    tabs=(TabSpec("to_confirm", _TO_CONFIRM, {"to_confirm": "yes"}, always=False),),
    actions=(
        record_action(
            "say_heard",
            T("sales.enquiry.say_heard", "Fill in how they heard of us"),
            "sales.lead_enquiry.change",
            _say_heard,
            ask=(
                ActionField(
                    "source",
                    T("sales.enquiry.say_heard.source", "Source"),
                    kind="record",
                    record="lead_source",
                ),
                ActionField(
                    "campaign",
                    T("sales.enquiry.say_heard.campaign", "Campaign"),
                    kind="record",
                    record="marketing_campaign",
                ),
            ),
            applies_to=lambda record: (
                not record.get("heard_source_id")
                and not record.get("heard_campaign_id")
            ),
            refusals=(_HEARD_ONE, _HEARD_ALREADY),
        ),
        record_action(
            "agreed_to_offers",
            T("sales.enquiry.offers", "They agreed to offers"),
            "sales.lead_enquiry.change",
            _agreed_to_offers,
            ask=(
                ActionField(
                    "by",
                    T("sales.enquiry.offers.by", "By"),
                    kind="select",
                    options=_offer_channels,
                    required=True,
                ),
                ActionField(
                    "how",
                    T("sales.enquiry.offers.how", "How they agreed"),
                    required=True,
                    max_length=120,
                ),
            ),
            when=lambda ctx: bool(_offer_channels(ctx)),
            refusals=(
                _ONLY_A_PERSON,
                _SAY_HOW,
                _NOT_CONNECTED,
                _NO_ADDRESS,
                _SAID_NO,
                _NOT_COUNTED,
            ),
        ),
    ),
    filter_words=(
        FilterSpec(
            "to_confirm",
            _TO_CONFIRM,
            options=(("yes", _TO_CONFIRM),),
            kind="choice",
            common=False,
        ),
        FilterSpec(
            "lead_id", T("sales.filter.lead", "Lead"), common=False, record="lead"
        ),
        FilterSpec(
            "conversation_ref",
            T("sales.filter.conversation", "Conversation"),
            common=False,
            record="conversation",
        ),
        FilterSpec(
            "campaign_id",
            T("sales.filter.campaign", "Campaign"),
            common=False,
            record="marketing_campaign",
        ),
    ),
)

#: Every kind Sales has: what the module is built from.
ALL_RESOURCES: Final = (*_LEADS_AND_ORDERS, ENQUIRY, FIELD_MATCH)
