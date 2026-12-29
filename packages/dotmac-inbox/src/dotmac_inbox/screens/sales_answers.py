"""``sales.conversation_answers``: when the customer wrote, and the first
message a person really sent after that, for whoever counts a lead's first
contact. What "really sent" means is `facts`', as for the inbox's own figure."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inbox import facts
from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, Message


def conversation_answers(
    db: Session, tenant_id: UUID, conversation_ref: str
) -> tuple[datetime | None, tuple[UUID, UUID, datetime] | None]:
    """Of the current round: since the last reopening, where there is one.
    No answer where a person had answered in an earlier round: that was the
    first contact, and a later one is not."""
    try:
        conversation_id = UUID(conversation_ref)
    except ValueError:
        return None, None
    row = db.get(Conversation, conversation_id)
    if row is None or row.tenant_id != tenant_id:
        return None, None
    asked, message, went = facts.first_sent(db, tenant_id, conversation_id)
    if message is None or went is None or message.author_id is None:
        return asked, None
    if facts.answered_before(db, tenant_id, conversation_id):
        return asked, None
    return asked, (message.id, message.author_id, went)


def chat_contact(
    db: Session, tenant_id: UUID, conversation_ref: str
) -> tuple[str, str, datetime] | None:
    """``sales.chat_contact``: the channel of a conversation, the address it is
    held with and when that writer last wrote, for whoever asks what they were
    sent. None where nothing came in."""
    try:
        conversation_id = UUID(conversation_ref)
    except ValueError:
        return None
    row = db.get(Conversation, conversation_id)
    if row is None or row.tenant_id != tenant_id or not row.contact:
        return None
    wrote = db.scalar(
        select(func.max(Message.occurred_at)).where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == row.id,
            Message.direction == Direction.INBOUND.value,
        )
    )
    return None if wrote is None else (row.channel, row.contact, wrote)


__all__ = ["chat_contact", "conversation_answers"]
