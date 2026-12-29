"""The one list of channels, and the connections people can choose among.

A connector declares its channel (``channels`` on the plugin); a new connector
brings its channel along. The integrator says which connections are set up, and
the module that keeps contacts says where a person can be reached. Nothing else
keeps a list of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel import push_addresses
from dotmac_kernel.models import Party

#: Kinds of address.
EMAIL: Final = "email"
PHONE: Final = "phone"
ACCOUNT: Final = "account"  # an identity on that service
PURPOSES: Final = ("marketing", "service", "notice", "survey", "code", "reply")


@dataclass(frozen=True, slots=True)
class Leads:
    """What a connector gives where it brings in leads."""

    #: A person; otherwise only numbers.
    person: bool
    #: The names of the answers it gives.
    fields: tuple[str, ...] = ()
    #: It hands over the words the person agreed to.
    consent_words: bool = False
    reference: str = ""  # "advert", "place" or nothing


@dataclass(frozen=True, slots=True)
class Channel:
    code: str
    name: str
    address: str = ACCOUNT
    #: Marketing may be sent on it; it always needs the person's yes.
    marketing: bool = False
    #: It can write first to one person; otherwise it only replies.
    sends: bool = True
    #: Hours after the person's last message in which free text may answer;
    #: 0: at any time.
    reply_window_hours: int = 0
    #: A first contact, or one outside the window, needs an approved text.
    approved_text: bool = False
    attachments: bool = False
    buttons: bool = False
    #: Characters in one message; 0: no limit is declared.
    max_length: int = 0
    reports_delivery: bool = False
    reports_read: bool = False
    costs_money: bool = False
    #: A customer sees what was said on it, on their own pages.
    portal: bool = True
    #: It brings in leads; apart from whether anything can be sent.
    leads: Leads | None = None


@dataclass(frozen=True, slots=True)
class Connection:
    """One set-up connection, by its own name."""

    id: UUID
    name: str
    channel: Channel
    on: bool  # for messages
    why: str = ""
    #: It sends and takes messages at all.
    messages: bool = True
    #: Its leads are being brought in.
    leads_on: bool = False


@dataclass(frozen=True, slots=True)
class Held:
    """An address the company holds for a person."""

    value: str
    proved: bool = False
    agreed: bool = False  # said yes to marketing on this channel
    main: bool = False  # the one set as their main address
    noted: bool = False  # staff wrote it on the person's contact card
    by_person: bool = False  # the person confirmed it themselves, by a code


@dataclass(frozen=True, slots=True)
class Outward:
    """What would reach real people or devices, and what was said to be a test.
    Names, for showing."""

    real: tuple[str, ...]
    said_test: tuple[str, ...] = ()


#: The application's own mail, which is no connection.
OWN_MAIL: Final = "this application's own mail"


@dataclass(frozen=True, slots=True)
class Reach:
    connection: Connection
    address: str
    proved: bool


_BUILT_IN: Final = {
    c.code: c
    for c in (
        Channel(
            "email",
            "E-mail",
            EMAIL,
            marketing=True,
            attachments=True,
            # SMTP says only that the mail server took it: accepted, never
            # delivered. A provider that reports says so on its own channel.
        ),
        Channel(
            "whatsapp",
            "WhatsApp",
            PHONE,
            marketing=True,
            reply_window_hours=24,
            approved_text=True,
            # the connector's message carries no files yet
            buttons=True,
            max_length=4096,
            reports_delivery=True,
            reports_read=True,
            costs_money=True,
        ),
        Channel("sms", "SMS", PHONE, marketing=True, costs_money=True),
        Channel("push", "Push", ACCOUNT),
    )
}
_DECLARED: dict[str, Channel] = {}
_SOURCE: list[Callable[[], Iterable[Channel]]] = []
_CONNECTIONS: list[Callable[[Session, UUID], Sequence[Connection]]] = []
_SENDER: list[Callable[[Session, UUID, str, str], bool]] = []
_OUTWARD: list[Callable[..., tuple[Any, Any]]] = []
_TEXT_PLACE: list[Callable[[Session, UUID, str, str, UUID | None], str]] = []
_ADDRESSES: list[Callable[[Session, UUID, UUID, str], Sequence[Held]]] = []


def declare(channel: Channel) -> None:
    _DECLARED[channel.code] = fitted(channel)


def fitted(channel: Channel) -> Channel:
    """A connector may say what it can do, never that a known channel takes
    another kind of address."""
    known = _BUILT_IN.get(channel.code)
    return channel if known is None else replace(channel, address=known.address)


def install_channel_source(source: Callable[[], Iterable[Channel]]) -> None:
    _SOURCE[:] = [source]


def declared() -> dict[str, Channel]:
    found = dict(_BUILT_IN)
    for source in _SOURCE:
        for item in source():
            found.setdefault(item.code, item)
    found.update(_DECLARED)
    return found


def find(code: str) -> Channel | None:
    code = (code or "").strip().lower()
    if code in _DECLARED:
        return _DECLARED[code]
    if code in _BUILT_IN:  # the common case never looks at the connectors
        return _BUILT_IN[code]
    return declared().get(code)


def channel(code: str) -> Channel:
    """An unknown one is the strictest: it only answers; no marketing, approved
    text only."""
    return find(code) or Channel(code, code, sends=False, approved_text=True)


def usable(item: Channel, purpose: str) -> bool:
    if purpose not in PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r}")
    if purpose == "reply":
        return True
    if purpose == "marketing":
        return item.sends and item.marketing
    if purpose == "code":
        return item.sends and item.address in (EMAIL, PHONE)
    return item.sends


def install_connections(
    lister: Callable[[Session, UUID], Sequence[Connection]],
) -> None:
    _CONNECTIONS[:] = [lister]


def connections_known() -> bool:
    """Whether this app has anything that sets connections up."""
    return bool(_CONNECTIONS)


def connections(db: Session, tenant_id: UUID) -> list[Connection]:
    return list(_CONNECTIONS[0](db, tenant_id)) if _CONNECTIONS else []


def offered(db: Session, tenant_id: UUID, purpose: str) -> list[Connection]:
    """What a person may choose now."""
    return [
        c
        for c in connections(db, tenant_id)
        if c.messages and c.on and usable(c.channel, purpose)
    ]


def lead_connections(db: Session, tenant_id: UUID) -> list[Connection]:
    """Which connections bring in leads now."""
    return [c for c in connections(db, tenant_id) if c.leads_on]


def chosen(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> list[Connection]:
    """Saved choices, in their order. One that is off or gone comes back
    ``on=False``: it waits, nothing takes its place."""
    held = {c.id: c for c in connections(db, tenant_id)}
    gone = Channel("", "", sends=False)
    return [
        held.get(i) or Connection(i, "", gone, False, "This connection is not set up")
        for i in ids
    ]


def outward(db: Session, tenant_id: UUID) -> Outward:
    """The one answer to "does this reach real people", for what must stay shut
    on an installation that is not production: the connections and the
    application's own mail. With nobody to say for the connections, they do."""
    from dotmac_kernel import config

    reader = outward_reader()
    if reader is None:
        real, said_test = ("connections that can't be read",), ()
    else:
        real, said_test = reader(db, tenant_id)
    if not config.own_mail_reaches_nobody():
        real = (*real, OWN_MAIL)
    elif not config.in_production():
        said_test = (*said_test, OWN_MAIL)
    return Outward(tuple(real), tuple(said_test))


def install_outward(reader: Callable[..., tuple[Any, Any]]) -> None:
    """``(db, tenant_id)``: the names of the connections that would reach real
    people, and of those said to reach none. Told by the integrator; the kernel
    only holds it."""
    _OUTWARD[:] = [reader]


def outward_reader() -> Callable[..., tuple[Any, Any]] | None:
    """None: nothing here can say."""
    return _OUTWARD[0] if _OUTWARD else None


def install_sender(
    chosen_one: Callable[[Session, UUID, str, str], bool],
) -> None:
    """``(db, tenant_id, channel, category)``: whether the connection chosen for
    this kind of message would send it now."""
    _SENDER[:] = [chosen_one]


def would_send(db: Session, tenant_id: UUID, code: str, category: str) -> bool:
    """Whether a message of this kind has its own chosen connection, on. False
    where nothing can say."""
    return bool(_SENDER) and _SENDER[0](db, tenant_id, code, category)


def install_text_place(
    place: Callable[[Session, UUID, str, str, UUID | None], str],
) -> None:
    """``(db, tenant_id, channel, category, connection_id)``: where the text of
    such a message goes, for whoever must put something in it."""
    _TEXT_PLACE[:] = [place]


def text_place(
    db: Session,
    tenant_id: UUID,
    code: str,
    category: str,
    connection_id: UUID | None = None,
) -> str:
    """``whole``: the text is sent as written. ``line``: it goes into the one
    place of an approved template, on one line. Empty: it is not sent, or nothing
    can say."""
    if not _TEXT_PLACE:
        return ""
    return _TEXT_PLACE[0](db, tenant_id, code, category, connection_id)


def install_person_addresses(
    lookup: Callable[[Session, UUID, UUID, str], Sequence[Held]],
) -> None:
    _ADDRESSES[:] = [lookup]


def person_addresses(
    db: Session, tenant_id: UUID, party_id: UUID, code: str
) -> list[Held]:
    """The person's addresses on this channel, proved ones first."""
    if code == "push":  # a sign-in's, kept by the kernel: no contact
        found = push_addresses.addresses(db, tenant_id, party_id)
        return [Held(address, proved=True) for address in found]
    if not _ADDRESSES:
        return []
    found = _ADDRESSES[0](db, tenant_id, party_id, code)
    return sorted(found, key=lambda held: not held.proved)


def known_emails(
    db: Session, tenant_id: UUID, party_ids: Iterable[UUID]
) -> frozenset[str]:
    """Every e-mail address these people are known by, lower case: the sign-in
    ones and those held in their contacts. To recognise a sender or a payer,
    never to open anything to them."""
    people = list(party_ids)
    found = set(
        db.scalars(
            select(Party.email).where(
                Party.tenant_id == tenant_id, Party.id.in_(people)
            )
        )
    )
    for party_id in people:
        held = person_addresses(db, tenant_id, party_id, EMAIL)
        found.update(one.value for one in held)
    return frozenset(str(one).strip().lower() for one in found if one)


def reaching(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    *,
    purpose: str,
    choices: Sequence[Connection],
    every: bool = False,
) -> list[Reach]:
    """The first of ``choices`` that reaches the person, or with ``every`` all
    that do; never two connections of one channel. A connection that is off
    keeps its channel: nothing takes its place (ask `chosen` and wait first)."""
    from dotmac_kernel import consent

    found: list[Reach] = []
    taken: set[str] = set()
    for connection in choices:
        code = connection.channel.code
        if code in taken:
            continue
        if not (connection.on and connection.messages):
            taken.add(code)
            continue
        if not usable(connection.channel, purpose):
            continue
        for held in person_addresses(db, tenant_id, party_id, code):
            if purpose == "marketing" and not held.agreed:
                continue
            if consent.suppression_reason(
                db, tenant_id, channel=code, address=held.value, category=purpose
            ):
                continue
            found.append(Reach(connection, held.value, held.proved))
            taken.add(code)
            break
        if found and not every:
            break
    return found


__all__ = [
    "ACCOUNT",
    "EMAIL",
    "OWN_MAIL",
    "PHONE",
    "PURPOSES",
    "Channel",
    "Connection",
    "Held",
    "Leads",
    "Outward",
    "Reach",
    "channel",
    "chosen",
    "connections",
    "connections_known",
    "declare",
    "declared",
    "find",
    "fitted",
    "install_channel_source",
    "install_connections",
    "install_outward",
    "install_person_addresses",
    "install_sender",
    "install_text_place",
    "known_emails",
    "lead_connections",
    "offered",
    "outward",
    "outward_reader",
    "person_addresses",
    "reaching",
    "text_place",
    "usable",
    "would_send",
]
