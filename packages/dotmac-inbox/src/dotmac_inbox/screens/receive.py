"""What the integrator hands over when a message arrives.

One conversation per contact, channel and account of ours. A sender whose
address is one customer's in Party is that customer; anyone else waits to be
linked by a person. Being handed the same event twice saves it once.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels as listed
from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    InboundIdentity,
    create_conversation,
    record_message,
)
from dotmac_inbox.models import Conversation
from dotmac_inbox.screens import ports
from dotmac_inbox.screens.channels import contact_form
from dotmac_inbox.threading import thread_key

_log: Final = logging.getLogger(__name__)

#: ``Partner(code, fn)``; ``fn(db, tenant_id, channel, address, event_ref,
#: occurred_at)``: somebody wrote "STOP" alone. Whoever sends marketing stops.
STOP_WORD_POINT: Final = "inbox.stop_word"


def _told() -> tuple[Any, ...]:
    try:
        found = active_contributions(STOP_WORD_POINT)
    except ContributionError:
        return ()
    return tuple(one.target for one in found)  # type: ignore[attr-defined]


def known_customer(
    db: Session, tenant_id: UUID, channel: str, contact: str
) -> UUID | None:
    """The one customer this address belongs to; none where there is no one or
    more than one, or no customers module."""
    form, port = contact_form(channel), ports.customer_port()
    if not (form and port):
        return None
    # linked by itself only by an address that is confirmed or was not claimed
    return port.of_contact(db, tenant_id, form, contact, proved_only=True)


def _earlier(db: Session, row: Conversation) -> UUID | None:
    """The customer's latest other conversation on the channel: a new one, from
    another address of theirs, goes on from it."""
    return db.scalar(
        sa.select(Conversation.id)
        .where(
            Conversation.tenant_id == row.tenant_id,
            Conversation.channel == row.channel,
            Conversation.customer_id == row.customer_id,
            Conversation.id != row.id,
        )
        .order_by(Conversation.last_message_at.desc(), Conversation.id.desc())
        .limit(1)
    )


def _adopt(
    db: Session, tenant_id: UUID, identity: InboundIdentity, connection_id: UUID
) -> None:
    """Staff wrote first on a connection that had brought nothing yet, so our
    address was not known: the answer's conversation is that one."""
    row = db.scalar(
        sa.select(Conversation).where(
            Conversation.tenant_id == tenant_id,
            Conversation.channel == identity.channel,
            Conversation.contact == identity.contact,
            Conversation.account_scope == str(connection_id),
        )
    )
    if row is None:
        return
    key = thread_key(identity)
    if db.scalar(
        sa.select(Conversation.id).where(
            Conversation.tenant_id == tenant_id, Conversation.thread_key == key
        )
    ):
        return
    row.account_scope, row.thread_key = identity.account_scope, key
    db.flush()


def receive(
    db: Session,
    *,
    tenant_id: UUID,
    channel: str,
    account_scope: str,
    contact: str,
    body: str,
    event_ref: str,
    occurred_at: datetime,
    subject: str | None = None,
    advert_ref: str = "",
    connection_id: UUID | None = None,
) -> Conversation:
    """``account_scope`` is our address the message came to; ``event_ref`` the
    integrator's own id of the event."""
    identity = InboundIdentity(
        channel=channel,
        account_scope=account_scope,
        contact=contact,
        subject=subject,
        body=body,
        supplied_message_ref=event_ref,
    )
    if connection_id is not None:
        _adopt(db, tenant_id, identity, connection_id)
    row = create_conversation(db, tenant_id=tenant_id, identity=identity)
    new = row.first_message_at is None
    # kept only where the connection sends: answers then go by it and no other
    if connection_id is not None and any(
        one.id == connection_id for one in listed.connections(db, tenant_id)
    ):
        row.connection_id = connection_id
    # where it came from is said once and never overwritten
    if advert_ref.strip() and not row.advert_ref:
        row.advert_ref = advert_ref.strip()[:240]
    if row.customer_id is None:
        row.customer_id = known_customer(db, tenant_id, channel, contact)
        ports.tickets_follow(db, tenant_id, row.id, row.customer_id)
    if new and row.customer_id is not None:
        row.continued_from_id = _earlier(db, row)
    record_message(
        db,
        tenant_id=tenant_id,
        conversation_id=row.id,
        identity=identity,
        direction=Direction.INBOUND,
        occurred_at=occurred_at,
    )
    db.flush()
    # alone and nothing else; a fault here hands the event in again, it is
    # never dropped
    if body.strip().casefold() == "stop":
        for told in _told():
            told(db, tenant_id, channel, contact, event_ref, occurred_at)
    _tell_tickets(db, tenant_id, row, event_ref, subject, occurred_at)
    return row


#: How the subject of an answer a mail program writes by itself begins.
_AUTOMATIC: Final = (
    "automatic reply",
    "auto:",
    "autoreply",
    "auto-reply",
    "auto reply",
    "out of office",
    "out-of-office",
    "i am away",
    "i'm away",
)


def is_automatic(subject: str | None) -> bool:
    return (subject or "").strip().lower().startswith(_AUTOMATIC)


def _tell_tickets(
    db: Session,
    tenant_id: UUID,
    row: Conversation,
    event_ref: str,
    subject: str | None,
    occurred_at: datetime,
) -> None:
    """A ticket made from this conversation hears that the customer wrote. A
    fault there never loses the message."""
    heard = getattr(ports.ticket_port(), "heard", None)
    if heard is None or is_automatic(subject):
        return
    try:
        with db.begin_nested():
            heard(db, tenant_id, row, event_ref, occurred_at)
    except Exception:  # the message is kept whatever happens
        _log.exception("a ticket was not told of a message")


def advert_of(db: Session, tenant_id: UUID, conversation_ref: str) -> str:
    """The advert a conversation started from, for whoever makes a lead of it
    (the application binds this). Empty: none, or no such conversation."""
    try:
        conversation_id = UUID(conversation_ref)
    except ValueError:
        return ""
    row = db.get(Conversation, conversation_id)
    if row is None or row.tenant_id != tenant_id:
        return ""
    return row.advert_ref or ""


__all__ = ["STOP_WORD_POINT", "advert_of", "known_customer", "receive"]
