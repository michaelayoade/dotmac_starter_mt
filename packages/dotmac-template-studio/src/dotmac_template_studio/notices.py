"""Notices: what a module declares, and the two lists it may add to.

A module that sends notices depends on `template_studio`, holds a `NoticeType`
constant, contributes it to `NOTICE_POINT` and passes the same object to
`notice_service.raise_notice`. A module that can address a further channel
contributes a `NoticeChannel` to `CHANNEL_POINT`. `email` is built in.

An administrator decides, per notice type, whether it is sent, over which
channels with which template, to whom, and when not to disturb.

Sending is not here: a raised notice becomes kernel dispatches
(`dotmac_kernel.delivery_dispatch`), and the channel's `DeliveryProvider` is
supplied by the integrator's connector.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import access_holds, channels, consent
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ContributionError,
    ExtensionPoint,
    Partner,
    active_contributions,
)
from dotmac_kernel.employment import company_domains, has_left, staff_address
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT, NoticeDeclaration
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_template_studio.contexts import RenderContext, register_contexts

NOTICE_POINT: Final[str] = "template_studio.notices"
CHANNEL_POINT: Final[str] = "template_studio.channels"
CONTACT_POINT: Final[str] = "template_studio.contacts"
#: The contacts of the customers a message is for: a kernel ``Partner`` of
#: ``contacts(db, tenant_id, customer party ids, mark) -> party ids``, from the
#: module that keeps them (no record kind needed).
PEOPLE_CONTACTS_POINT: Final[str] = "template_studio.people_contacts"
RECIPIENT_POINT: Final[str] = "template_studio.recipients"
#: The audience an administrator switches on for a kind with a contact mark.
CONTACTS: Final[str] = "contacts"
#: The channel that is shown to the person in the application.
SCREEN: Final[str] = "screen"
_CODE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,19}$")
MAX_CODE_LENGTH: Final[int] = 80


@dataclass(frozen=True)
class NoticeType:
    """One thing a module may tell people about.

    `audiences` names the people the module can identify when it raises the
    notice (the requester, the approvers). Roles are added by the administrator.
    `channels` are the ones switched on until an administrator says otherwise.
    """

    code: str
    label: str
    variables: tuple[str, ...]
    audiences: tuple[str, ...] = ()
    channels: tuple[str, ...] = ("email",)
    category: str = "notice"
    #: After this many hours a message not yet sent is not sent any more; the
    #: administrator may change it. 0: never too old.
    stale_after_hours: int = 72
    #: It still goes when the event behind it was delivered late (a paper the
    #: person must have). So does anything that is never too old.
    late_too: bool = False
    #: The mark a contact must carry to be told this. None: no contact ever is.
    contact_mark: str | None = None
    #: False: it says what it must without the link, so outside a screen it goes
    #: with an empty one while the application's address is not set.
    needs_link: bool = True
    #: ``still_valid(db, tenant_id, key) -> reason | None``, asked just before
    #: sending: a reason withdraws the message.
    still_valid: Callable[[Session, UUID, str], str | None] | None = None
    #: It must never be sent without asking whether it is still so (payment
    #: reminders, warnings, confirmations): the start is refused without a check.
    must_check: bool = False
    #: It warns that a service stops; who it did not reach is listed for staff.
    warns_of_stop: bool = False
    #: False: it belongs to the service, so the person told can't switch it off.
    may_opt_out: bool = True
    #: A list of messages says neither who this went to nor finds it by name.
    hides_recipient: bool = False
    #: The record kind it is about, where its code doesn't begin with it.
    about: str = ""
    #: It can't be held back: no quiet hours are saved or applied for it.
    no_quiet_hours: bool = False
    #: It shows private data: it goes to the sign-in address or one confirmed
    #: as theirs, never to one that was only typed in.
    proved_only: bool = False
    types: Mapping[str, str] = field(default_factory=dict)
    sample: Mapping[str, Any] = field(default_factory=dict)
    #: Read in "My messages" also while suspended: the person's own matter.
    way_in: bool = False
    #: See `NoticeDeclaration.outside` and ``else_right``.
    outside: tuple[str, ...] | None = None
    else_right: str | None = None
    #: The person's own matter told without details: a suspended person hears
    #: it, only by e-mail at a private address they confirmed themselves.
    privately: bool = False
    #: A payment mail: one still queued when its reader is suspended is
    #: replaced, as it leaves, by the private word.
    own_money: bool = False

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code) or len(self.code) > MAX_CODE_LENGTH:
            raise ContributionError(f"notice code {self.code!r} must be 'module.name'")
        for name in (*self.audiences, *self.channels):
            if not _NAME.fullmatch(name):
                raise ContributionError(f"{self.code}: invalid name {name!r}")
        if CONTACTS in self.audiences:
            raise ContributionError(f"{self.code}: {CONTACTS!r} is reserved")
        if self.way_in and len(self.audiences) != 1:
            raise ContributionError(f"{self.code}: way_in is said by a message to one")
        if self.privately and (
            self.variables != ("day",)
            or self.channels != ("email",)
            or len(self.audiences) != 1
        ):
            raise ContributionError(
                f"{self.code}: privately is one reader, e-mail and the day only"
            )
        if self.outside and set(self.outside) - set(self.audiences):
            raise ContributionError(f"{self.code}: outside names its own audiences")
        if self.must_check and self.still_valid is None:
            raise ContributionError(f"{self.code}: needs a check before sending")
        if self.stale_after_hours < 0:
            raise ContributionError(f"{self.code}: an age limit is not negative")
        self.context()  # an invalid variable fails at declaration

    @property
    def default_template_slug(self) -> str:
        return self.code.replace(".", "-").replace("_", "-")

    def context(self) -> RenderContext:
        """The render context templates for this notice are written against."""
        return RenderContext(
            name=self.code,
            description=self.label,
            variables=self.variables,
            types=self.types,
            sample=self.sample,
        )


#: Who a customer is named as among a notice's audiences.
_CUSTOMER_AUDIENCES: Final = frozenset({"customer", "contact"})


def told_to_customers(notice: NoticeType) -> bool:
    """Whether a customer's own page offers to switch this kind off: it is said
    to a customer or their contact, or it is marketing. What is said to staff,
    suppliers or whoever a document is made for isn't offered there."""
    return notice.category == "marketing" or bool(
        _CUSTOMER_AUDIENCES.intersection(notice.audiences)
    )


@dataclass(frozen=True)
class NoticeChannel:
    """A way to reach a person: `address(db, tenant_id, party_id)`, or None."""

    code: str
    label: str
    address: Callable[[Session, UUID, UUID], str | None]


@dataclass(frozen=True)
class ContactSource:
    """The contacts of one kind of record, from the module that keeps them.

    ``contacts(db, tenant_id, record_id, mark)`` returns the people of those
    contacts that are active and carry ``mark``, and nobody else."""

    code: str
    contacts: Callable[[Session, UUID, UUID, str], Sequence[UUID]]


@dataclass(frozen=True)
class RecipientSource:
    """Who a record stands for when it is not a person, from the module that
    keeps it: ``members(db, tenant_id, id)`` for a group,
    ``address(db, tenant_id, id, slot, channel)`` for an address it holds. A
    caller never passes an address itself."""

    code: str
    members: Callable[[Session, UUID, UUID], Sequence[UUID]] | None = None
    address: Callable[[Session, UUID, UUID, str, str], str | None] | None = None
    #: The groups a person can pick, ``(id, label)``, where a module offers them.
    choices: Callable[[Session, UUID], Sequence[tuple[UUID, str]]] | None = None


def _still_reached() -> Any:
    """Switched on, or a customer all the same: somebody switched off for staff
    who keeps their portal. Staff messages drop the switched off before an
    address is asked for (``notice_service._targets``)."""
    from dotmac_kernel.portal_auth import person_works

    return person_works()


def _leavers(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    channel: str,
    held: channels.Held,
    customer: bool,
) -> bool:
    """Whether a message may go there after somebody's last working day. As a
    customer: the ordinary rule, never to the staff sign-in address or the
    company's. About their work: only what they confirmed themselves, private,
    and no e-mail at all while the company's mail domains aren't said."""
    if not customer and not held.by_person:
        return False
    if channel != "email":
        return True
    if not customer and not company_domains(db, tenant_id):
        return False
    return not staff_address(db, tenant_id, party_id, held.value)


def screen_address(db: Session, tenant_id: UUID, party_id: UUID) -> str | None:
    found = db.scalar(
        select(Party.id).where(
            Party.tenant_id == tenant_id,
            Party.id == party_id,
            _still_reached(),
        )
    )
    return None if found is None else str(found)


def reach_address(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    channel: str = "email",
    *,
    category: str = "notice",
    proved_only: bool = False,
    customer: bool = False,
    private: bool = False,
) -> str | None:
    """The one rule for which address a person or company is reached on.

    E-mail: the address somebody signs in with, where they have one. Somebody
    switched off (a leaver who stays a customer) is written to only on an
    address in their contacts that is confirmed or that staff wrote there. The
    sign-in one only where they confirmed it themselves, and then last: it is
    often the work mailbox that closes with the job, also in an application
    that keeps no employment. With none of these there is no address. After
    somebody's last working day the kind of message decides (``customer``,
    `_leavers`). Else, and on every other channel, the main one held in their
    contacts, then the others. One typed in and not confirmed will do; one only
    claimed for them or ended is not held at all. ``proved_only``: only a
    confirmed one.
    Marketing: only one that said yes. One that may not be sent to (bounced for
    good) is passed over; where every one of them is, the main one is returned,
    so the message is listed as stopped: sending asks again and sends nothing.
    Somebody suspended or held completely is reached like a leaver."""
    person = db.execute(
        select(Party.email, Party.is_active).where(
            Party.tenant_id == tenant_id, Party.id == party_id, _still_reached()
        )
    ).first()
    if person is None:
        return None
    marketing = consent.is_marketing(category)
    own = deliverable(person[0]) if channel == "email" and not marketing else None
    on = bool(person[1])
    sign_in = str(person[0] or "").strip().lower()
    # Who may not work is reached about it where a leaver is: the address they
    # signed in with is often the work mailbox they can't open. ``private``: the
    # same whatever they are now.
    left = (
        private
        or has_left(db, tenant_id, party_id)
        or (not customer and party_id in access_holds.suspended(db, tenant_id))
    )
    if own and on and not left:
        return own
    held = [
        one
        for one in channels.person_addresses(db, tenant_id, party_id, channel)
        if deliverable(one.value)
        and (on or one.proved or one.noted)
        and (on or one.by_person or one.value.strip().lower() != sign_in)
        and (not left or _leavers(db, tenant_id, party_id, channel, one, customer))
        and (one.proved or not proved_only)
        and (one.agreed or not marketing)
    ]
    # for somebody switched off, the sign-in address comes last
    held.sort(key=lambda one: (not on and one.value == own, not one.main))
    for one in held:
        if not consent.suppression_reason(
            db, tenant_id, channel=channel, address=one.value, category=category
        ):
            return one.value
    return held[0].value if held else None


def email_address(db: Session, tenant_id: UUID, party_id: UUID) -> str | None:
    return reach_address(db, tenant_id, party_id)


def deliverable(address: str | None) -> str | None:
    """``None`` for a made-up address: nothing under these names can arrive."""
    if address and address.strip().lower().endswith((".local", ".invalid")):
        return None
    return address


EMAIL_CHANNEL: Final = NoticeChannel("email", "Email", email_address)
SCREEN_CHANNEL: Final = NoticeChannel(SCREEN, "On screen", screen_address)
BUILT_IN_CHANNELS: Final = (EMAIL_CHANNEL, SCREEN_CHANNEL)

NOTICE_EXTENSION_POINTS: Final = (
    ExtensionPoint(
        NOTICE_POINT,
        NoticeType,
        on_install=lambda entries: register_notice_contexts(entries),
        across=lambda entries: _messages_are_complete(entries),
        asks=(
            Ask(
                "still_valid",
                when="save",
                # the notice's name and channels, on the rules' pages
                shown="nothing",
            ),
        ),
        # its name and channels, on the rules' pages
        shown="asker:template_studio.notice_rule",
        names={"about": "record"},
    ),
    ExtensionPoint(
        NOTICE_DECLARATIONS_POINT,
        NoticeDeclaration,
        on_install=lambda entries: register_declared_contexts(entries),
        # asked by delivery just before a message goes; a fault sends nothing
        asks=(
            Ask(
                "still_valid",
                when="save",
                shown="nothing",
            ),
        ),
        # its name and channels, on the rules' pages
        shown="asker:template_studio.notice_rule",
        names={"about": "record"},
    ),
    ExtensionPoint(CHANNEL_POINT, NoticeChannel),
    ExtensionPoint(
        MESSAGE_TEXTS_POINT,
        MessageText,
        key="key",
        asks=(),
        # the wording is read in the messages sent with it
        shown="asker:template_studio.messages",
    ),
    # who is given here gets the message, so their address stands in the list
    # of messages
    ExtensionPoint(
        CONTACT_POINT,
        ContactSource,
        asks=(Ask("contacts", when="save", shown="asker:template_studio.messages"),),
    ),
    ExtensionPoint(
        PEOPLE_CONTACTS_POINT,
        Partner,
        asks=(),
        shown="asker:template_studio.messages",
    ),
    ExtensionPoint(
        RECIPIENT_POINT,
        RecipientSource,
        asks=(
            Ask("choices", when="page", shown="asker:template_studio.notice_rule"),
            Ask("address", when="save", shown="asker:template_studio.messages"),
            Ask("members", when="save", shown="asker:template_studio.messages"),
        ),
    ),
)
#: Sent in place of a message about somebody's own money to who is suspended
#: (``raise_notice(instead=)``).
OWN_MONEY: Final = NoticeType(
    code="template_studio.own_money",
    label="News about your own money while you are suspended",
    variables=("day",),
    audiences=("payee",),
    outside=(),
    channels=("email",),
    privately=True,
    # the only thing that still reaches them about their money
    may_opt_out=False,
    sample={"day": "3 March"},
)
NOTICE_CONTRIBUTIONS: Final = (
    *(Contribution(CHANNEL_POINT, channel) for channel in BUILT_IN_CHANNELS),
    Contribution(NOTICE_POINT, OWN_MONEY),
    Contribution(
        MESSAGE_TEXTS_POINT,
        MessageText(
            OWN_MONEY.code,
            "A matter of your money",
            "There is news about a claim, payment or payslip of yours. Ask your "
            "finance team about it. Sent {day}.",
            "email",
        ),
    ),
)


def register_notice_contexts(entries: tuple[object, ...]) -> None:
    register_contexts(*(e.context() for e in entries if isinstance(e, NoticeType)))


def _installed(point: str) -> tuple[object, ...]:
    try:
        return active_contributions(point)
    except ContributionError:
        return ()


def _from_declaration(entry: NoticeDeclaration) -> NoticeType:
    """A message declared through the kernel, as this module's own kind."""
    check = entry.still_valid
    return NoticeType(
        code=entry.code,
        label=entry.label,
        variables=entry.variables,
        audiences=entry.audiences,
        channels=entry.channels,
        types=dict(entry.types),
        sample=dict(entry.sample),
        warns_of_stop=entry.warns_of_stop,
        hides_recipient=entry.hides_recipient,
        way_in=entry.way_in,
        may_opt_out=entry.may_opt_out,
        own_money=entry.own_money,
        about=entry.about,
        outside=entry.outside,
        else_right=entry.else_right,
        must_check=entry.must_check,
        still_valid=None
        if check is None
        else lambda db, tenant_id, key: check(db, tenant_id, key, datetime.now(UTC)),
    )


def register_declared_contexts(entries: tuple[object, ...]) -> None:
    register_notice_contexts(
        tuple(_from_declaration(e) for e in entries if isinstance(e, NoticeDeclaration))
    )


def installed_kinds() -> dict[str, NoticeType]:
    """The kinds modules contribute as their own, which a person's page offers
    to switch off; what is only declared through the kernel is not among them."""
    return {e.code: e for e in _installed(NOTICE_POINT) if isinstance(e, NoticeType)}


def _messages_are_complete(entries: Mapping[str, tuple[object, ...]]) -> None:
    """At composition, over every declared message. One to somebody says who of
    them is from outside, or a warning a customer is owed could be lost. Each
    channel it names has a starting text, or nobody is told by it."""
    declared = (
        *entries.get(NOTICE_POINT, ()),
        *entries.get(NOTICE_DECLARATIONS_POINT, ()),
    )
    kinds = [
        e if isinstance(e, NoticeType) else _from_declaration(e)
        for e in declared
        if isinstance(e, NoticeType | NoticeDeclaration)
    ]
    if unsaid := sorted(k.code for k in kinds if k.audiences and k.outside is None):
        raise ContributionError(f"say `outside=` on the message: {', '.join(unsaid)}")
    said = {
        t.key
        for t in entries.get(MESSAGE_TEXTS_POINT, ())
        if isinstance(t, MessageText)
    }
    if missing := sorted(
        key for k in kinds for c in k.channels if (key := f"{k.code}:{c}") not in said
    ):
        raise ContributionError(f"no starting text for: {', '.join(missing)}")


def installed_notices() -> dict[str, NoticeType]:
    found = {
        e.code: _from_declaration(e)
        for e in _installed(NOTICE_DECLARATIONS_POINT)
        if isinstance(e, NoticeDeclaration)
    }
    found.update(
        (e.code, e) for e in _installed(NOTICE_POINT) if isinstance(e, NoticeType)
    )
    return found


def people_contacts(
    db: Session, tenant_id: UUID, customers: Sequence[UUID], mark: str
) -> set[UUID]:
    found: set[UUID] = set()
    for entry in _installed(PEOPLE_CONTACTS_POINT):
        if isinstance(entry, Partner):
            found.update(entry.target(db, tenant_id, customers, mark))  # type: ignore[operator]
    return found


def contact_source(record_type: str) -> ContactSource | None:
    for entry in _installed(CONTACT_POINT):
        if isinstance(entry, ContactSource) and entry.code == record_type:
            return entry
    return None


def recipient_source(record_type: str) -> RecipientSource | None:
    for entry in _installed(RECIPIENT_POINT):
        if isinstance(entry, RecipientSource) and entry.code == record_type:
            return entry
    return None


def starting_text(code: str, channel: str) -> MessageText | None:
    """The text the sending module ships for this message, if it does."""
    for entry in _installed(MESSAGE_TEXTS_POINT):
        if (
            isinstance(entry, MessageText)
            and entry.code == code
            and entry.channel == channel
        ):
            return entry
    return None


def group_choices(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    """Every group a message can be sent to, as ``("<kind>:<id>", label)``."""
    return [
        (f"{entry.code}:{record_id}", label)
        for entry in _installed(RECIPIENT_POINT)
        if isinstance(entry, RecipientSource) and entry.choices is not None
        for record_id, label in entry.choices(db, tenant_id)
    ]


def installed_channels() -> dict[str, NoticeChannel]:
    """Every contributed channel, and every declared one that writes first to
    a person, reached at the address held for it."""
    try:
        entries = active_contributions(CHANNEL_POINT)
    except ContributionError:
        entries = BUILT_IN_CHANNELS
    return with_declared(e for e in entries if isinstance(e, NoticeChannel))


def with_declared(entries: Iterable[NoticeChannel]) -> dict[str, NoticeChannel]:
    found = {e.code: e for e in entries}
    for code, said in channels.declared().items():
        if said.sends and code not in found:
            found[code] = NoticeChannel(code, said.name, partial(_held_address, code))
    return found


def _held_address(
    code: str, db: Session, tenant_id: UUID, party_id: UUID
) -> str | None:
    return reach_address(db, tenant_id, party_id, code)


def address_for(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    channel: NoticeChannel,
    notice: NoticeType | None,
    customer: bool = False,
) -> str | None:
    """A person's address for this kind of message. A channel a module brought
    with its own address answers itself."""
    ruled = channel.address is email_address or (
        isinstance(channel.address, partial) and channel.address.func is _held_address
    )
    if not ruled:
        return channel.address(db, tenant_id, party_id)
    return reach_address(
        db,
        tenant_id,
        party_id,
        channel.code,
        # a kind nobody knows (its module just switched off) may be anything:
        # only a confirmed address
        category="notice" if notice is None else notice.category,
        proved_only=True if notice is None else notice.proved_only,
        customer=customer,
        private=notice is None or notice.privately,
    )


def choosable(
    db: Session,
    tenant_id: UUID,
    every: Mapping[str, NoticeChannel],
    keep: Iterable[str] = (),
) -> dict[str, NoticeChannel]:
    """What a person may pick: a declared channel only while a connection for
    it is on. One already picked stays, and says it is not set up."""
    connected = {c.channel.code for c in channels.offered(db, tenant_id, "notice")}
    if not channels.connections_known():
        connected = {EMAIL_CHANNEL.code}
    declared = channels.declared()
    found = {
        code: item
        for code, item in every.items()
        if code not in declared or code in connected
    }
    for code in keep:
        if code in every and code not in found:
            item = every[code]
            found[code] = replace(item, label=f"{item.label} (not set up)")
    return found


__all__ = [
    "BUILT_IN_CHANNELS",
    "CHANNEL_POINT",
    "CONTACTS",
    "CONTACT_POINT",
    "PEOPLE_CONTACTS_POINT",
    "people_contacts",
    "ContactSource",
    "EMAIL_CHANNEL",
    "NOTICE_CONTRIBUTIONS",
    "NOTICE_EXTENSION_POINTS",
    "NOTICE_POINT",
    "OWN_MONEY",
    "RECIPIENT_POINT",
    "SCREEN",
    "SCREEN_CHANNEL",
    "ContactSource",
    "NoticeChannel",
    "NoticeType",
    "RecipientSource",
    "address_for",
    "contact_source",
    "deliverable",
    "group_choices",
    "installed_channels",
    "installed_notices",
    "reach_address",
    "recipient_source",
    "register_notice_contexts",
    "starting_text",
    "PEOPLE_CONTACTS_POINT",
    "people_contacts",
]
