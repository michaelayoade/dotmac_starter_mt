"""A visit's technician writes into the customer's conversation, as the company:
the ticket's conversation, else their latest one on a phone channel. Never a new
conversation, and only where a reply may go now."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Party
from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import VISIT_REF, Conversation, Message
from dotmac_inbox.screens import commands, ports
from dotmac_inbox.screens.channels import BY_HAND, contact_form

#: As many last digits tell one telephone number from another, however the
#: country code or the leading nought was written.
_DIGITS = 9


def _number(said: str) -> str:
    digits = "".join(sign for sign in said if sign.isdigit())
    return digits[-_DIGITS:] if len(digits) >= _DIGITS else ""


def _found(
    db: Session,
    tenant_id: UUID,
    accounts: Sequence[UUID],
    ticket_id: UUID | None,
    at: datetime,
    phone: str = "",
    *,
    replying: bool = True,
) -> Conversation | None:
    """``accounts``: the customer's. ``replying``: only one a reply may go to."""

    def fits(row: Conversation) -> bool:
        return not replying or commands.why_not(db, tenant_id, row, at) is None

    theirs = sa.select(Conversation).where(
        Conversation.tenant_id == tenant_id,
        Conversation.customer_id.in_(accounts),
        Conversation.channel.not_in((BY_HAND, "review")),
    )
    newest = Conversation.updated_at.desc()
    wanted = _number(phone)
    if wanted:
        for row in db.scalars(theirs.order_by(newest).limit(20)):
            if (
                contact_form(row.channel) == "phone"
                and row.connection_id is not None
                and _number(row.contact) == wanted
                and fits(row)
            ):
                return row
    tickets = ports.ticket_port()
    if ticket_id is not None and tickets is not None:
        of_ticket = tickets.conversations(tenant_id, ticket_id)
        row = db.scalar(
            theirs.where(Conversation.id.in_(of_ticket)).order_by(newest).limit(1)
        )
        if row is not None and fits(row):
            return row
    for row in db.scalars(theirs.order_by(newest).limit(20)):
        if (
            contact_form(row.channel) == "phone"
            and row.connection_id is not None
            and fits(row)
        ):
            return row
    return None


def _accounts(db: Session, tenant_id: UUID, party_id: UUID) -> Sequence[UUID]:
    """A visit names the person or company; a conversation their account."""
    port = ports.customer_port()
    return [] if port is None else port.accounts_of_party(db, tenant_id, party_id)


def written(tenant_id: UUID, conversation_id: UUID, visit: Any) -> Any:
    """In SQL: whether something in the conversation was written from the visit
    whose id is the column ``visit``."""
    ref = sa.literal(VISIT_REF) + sa.cast(visit, sa.String) + ":"
    return sa.exists().where(
        Message.tenant_id == tenant_id,
        Message.conversation_id == conversation_id,
        Message.supplied_message_ref.startswith(ref),
    )


def can(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    ticket_id: UUID | None,
    at: datetime,
) -> bool:
    accounts = _accounts(db, tenant_id, party_id)
    return _found(db, tenant_id, accounts, ticket_id, at) is not None


def write(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    ticket_id: UUID | None,
    body: str,
    ref: str,
    author: UUID,
    at: datetime,
    phone: str = "",
) -> bool:
    """Whether it is in the conversation. ``ref`` is the visit's own; the
    technician's name stands before what they wrote."""
    accounts = _accounts(db, tenant_id, party_id)
    row = _found(db, tenant_id, accounts, ticket_id, at, phone)
    if row is None:
        return False
    row = db.get(Conversation, row.id, with_for_update=True)
    who = db.get(Party, author)
    if row is None or who is None or who.tenant_id != tenant_id:
        return False
    ref = VISIT_REF + ref
    if not commands.said_already(db, tenant_id, row, ref):
        said = f"{who.display_name}: {body}"
        commands.send_reply(db, tenant_id, row, said, ref=ref, author=author, at=at)
    return True


#: The most lines a visit's page carries, the newest.
_LINES = 100


def read(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    ticket_id: UUID | None,
    visit_id: UUID,
    phone: str,
    since: datetime,
    at: datetime,
) -> list[tuple[datetime, bool, UUID | None, str]]:
    """``(when, from the customer, author, text)`` of what belongs to the visit:
    the conversations written in from it, else the one a message would go to;
    since the visit was made, and the message its ticket came from. Never a
    note between colleagues, never another customer's."""
    accounts = _accounts(db, tenant_id, party_id)
    if not accounts:
        return []
    mine = [
        row.id
        for row in db.scalars(
            sa.select(Conversation).where(
                Conversation.tenant_id == tenant_id,
                Conversation.customer_id.in_(accounts),
                Conversation.id.in_(
                    sa.select(Message.conversation_id).where(
                        Message.tenant_id == tenant_id,
                        Message.supplied_message_ref.startswith(
                            f"{VISIT_REF}{visit_id}:", autoescape=True
                        ),
                    )
                ),
            )
        )
    ]
    if not mine:
        found = _found(
            db, tenant_id, accounts, ticket_id, at, phone, replying=False
        )
        mine = [] if found is None else [found.id]
    wanted = sa.and_(Message.conversation_id.in_(mine), Message.occurred_at >= since)
    tickets = ports.ticket_port()
    source = (
        None
        if ticket_id is None or tickets is None
        else tickets.made_from(db, tenant_id, ticket_id)
    )
    if source is not None:
        wanted = sa.or_(
            wanted,
            sa.and_(
                Message.id == source,
                Message.conversation_id.in_(
                    sa.select(Conversation.id).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.customer_id.in_(accounts),
                    )
                ),
            ),
        )
    rows = db.scalars(
        sa.select(Message)
        .where(
            Message.tenant_id == tenant_id,
            Message.direction.in_(
                (Direction.INBOUND.value, Direction.OUTBOUND.value)
            ),
            wanted,
        )
        .order_by(Message.occurred_at.desc(), Message.id)
        .limit(_LINES)
    ).all()
    return [
        (
            row.occurred_at,
            row.direction == Direction.INBOUND.value,
            None if row.direction == Direction.INBOUND.value else row.author_id,
            row.body or "",
        )
        for row in reversed(rows)
    ]


__all__ = ["can", "read", "write", "written"]
