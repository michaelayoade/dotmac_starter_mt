"""A rating after a conversation: once, by the channel the person used.

The surveys ask and keep it; this module says when a conversation is over, where
its link may go and puts the score among the conversation's facts. The website
chat asks in its own window, and a ticket's conversation is the ticket's."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import rating_road
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.record_actions import after_action
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    Message,
    facts,
)
from dotmac_inbox.lifecycle import Status
from dotmac_inbox.models import ChatRating, Conversation, ConversationFact, answers_them
from dotmac_inbox.screens import commands, ports
from dotmac_inbox.screens.channels import BY_HAND
from dotmac_inbox.webchat import ports as chat_ports

RESOLVED_EVENT: Final = "inbox.conversation.resolved"
TICKETED_EVENT: Final = "inbox.conversation.ticketed"
SUBJECT: Final = "conversation"
#: Asked in their own window, answered nowhere, or written down by hand.
_NEVER: Final = ("webchat", "website", "review", BY_HAND)


def _reachable(db: Session, tenant_id: UUID, row: Conversation) -> bool:
    return (
        row.channel not in _NEVER
        and row.connection_id is not None
        and commands.why_not(db, tenant_id, row, datetime.now(UTC)) is None
    )


def _ticket_has(db: Session, tenant_id: UUID, conversation_id: UUID) -> bool:
    tickets = ports.ticket_port()
    return tickets is not None and tickets.linked(db, tenant_id, conversation_id)


def _rated_in_round(
    db: Session,
    tenant_id: UUID,
    subject_id: str,
    at: datetime,
    ends: Sequence[datetime],
) -> bool:
    """A round runs from opening to resolved: two moments are in the same one
    where nobody opened the conversation again between them."""
    conversation_id = UUID(subject_id)
    # the website chat's own window keeps its rating, one for the chat
    if db.scalar(
        sa.select(ChatRating.id)
        .where(
            ChatRating.tenant_id == tenant_id,
            ChatRating.conversation_id == conversation_id,
        )
        .limit(1)
    ):
        return True
    for end in ends:
        low, high = sorted((end, at))
        if not db.scalar(
            sa.select(ConversationFact.id)
            .where(
                ConversationFact.tenant_id == tenant_id,
                ConversationFact.conversation_id == conversation_id,
                ConversationFact.fact == facts.REOPENED,
                ConversationFact.at > low,
                ConversationFact.at <= high,
            )
            .limit(1)
        ):
            return True
    return False


def _resolved(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: Key
) -> None:
    if model is not Conversation or code != "resolve":
        return
    row = ctx.db.get(Conversation, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return
    if not _reachable(ctx.db, ctx.tenant_id, row) or _ticket_has(
        ctx.db, ctx.tenant_id, row.id
    ):
        return
    team = facts.team_of(ctx.db, ctx.tenant_id, row.id)
    enqueue_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=RESOLVED_EVENT,
        payload={
            "conversation_id": str(row.id),
            "channel": row.channel,
            # no customer: the conversation stands for whoever wrote
            "customer_ref": str(row.customer_id or row.id),
            "team_id": "" if team is None else str(team),
            "team_label": chat_ports.team_name(ctx.db, ctx.tenant_id, row.id),
            "at": ctx.now.isoformat(),
        },
    )


def ticketed(ctx: ListContext, conversation_id: UUID) -> None:
    """A ticket took the conversation: an unanswered asking is withdrawn."""
    enqueue_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=TICKETED_EVENT,
        payload={"conversation_id": str(conversation_id), "at": ctx.now.isoformat()},
    )


def _found(db: Session, tenant_id: UUID, subject_id: str) -> Conversation | None:
    row = db.get(Conversation, UUID(subject_id))
    return None if row is None or row.tenant_id != tenant_id else row


def _road(
    db: Session, tenant_id: UUID, subject_id: str
) -> tuple[str, str, UUID | None] | None:
    row = _found(db, tenant_id, subject_id)
    # asked again at sending: written again, or taken by a ticket meanwhile
    if (
        row is None
        or row.status != Status.RESOLVED.value
        or _ticket_has(db, tenant_id, row.id)
        or not _reachable(db, tenant_id, row)
    ):
        return None
    return row.channel, row.contact or "", row.connection_id


def _answered(
    db: Session, tenant_id: UUID, subject_id: str, score: int, at: datetime
) -> None:
    row = _found(db, tenant_id, subject_id)
    if row is None:
        return
    person = db.scalar(
        sa.select(Message.author_id)
        .where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == row.id,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            answers_them(),
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(1)
    )
    facts.rated(db, tenant_id, row.id, person, score, at)


def install() -> None:
    after_action(_resolved)
    rating_road.bind(
        SUBJECT,
        rating_road.Rated(
            road=_road,
            answered=_answered,
            only_road=True,
            rated_in_round=_rated_in_round,
        ),
    )


__all__ = ["RESOLVED_EVENT", "SUBJECT", "TICKETED_EVENT", "install", "ticketed"]
