"""Answers a visitor hasn't seen go by mail, only to an address they confirmed
with a code. Otherwise they wait in the chat."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    Message,
)
from dotmac_inbox.models import Conversation, WebChat
from dotmac_inbox.screens import ports as ports_of_inbox
from dotmac_inbox.webchat import names, ports, settings
from dotmac_inbox.webchat.common import chat_off

_BATCH = 50


def mailable(
    db: Session, tenant_id: UUID, conversation: Conversation, chat: WebChat
) -> bool:
    """Once a chat is linked to a customer, however it was, answers go only to
    an address that customer has."""
    if conversation.customer_id is None:
        return True
    port = ports_of_inbox.customer_port()
    return port is not None and port.has_contact(
        db, tenant_id, conversation.customer_id, "email", chat.confirmed_address
    )


def mail_unseen(db: Session, tenant_id: UUID, now: datetime) -> int:
    """One message for each chat with answers its visitor has not seen."""
    send = ports.mailer()
    # switched off: nothing is sent or mailed
    if send is None or chat_off(db, tenant_id):
        return 0
    away = int(settings.chosen(db, tenant_id, settings.MAIL_AFTER_MINUTES))
    unseen = sa.and_(
        Message.tenant_id == WebChat.tenant_id,
        Message.conversation_id == WebChat.conversation_id,
        Message.direction == Direction.OUTBOUND.value,
        Message.occurred_at > WebChat.seen_at,
        sa.or_(
            WebChat.mailed_through.is_(None),
            Message.occurred_at > WebChat.mailed_through,
        ),
    )
    chats = db.scalars(
        sa.select(WebChat)
        .join(
            Conversation,
            sa.and_(
                Conversation.tenant_id == WebChat.tenant_id,
                Conversation.id == WebChat.conversation_id,
                Conversation.deleted_at.is_(None),
            ),
        )
        .where(
            WebChat.tenant_id == tenant_id,
            WebChat.confirmed_form == "email",
            WebChat.blocked_at.is_(None),
            WebChat.seen_at < now - timedelta(minutes=away),
            sa.exists().where(unseen),
        )
        .limit(_BATCH)
        .with_for_update(skip_locked=True, of=WebChat)
    ).all()
    sent = 0
    for chat in chats:
        since = max(
            value if value.tzinfo else value.replace(tzinfo=UTC)
            for value in (chat.seen_at, chat.mailed_through or chat.seen_at)
        )
        replies = db.scalars(
            sa.select(Message)
            .where(
                Message.tenant_id == tenant_id,
                Message.conversation_id == chat.conversation_id,
                Message.direction == Direction.OUTBOUND.value,
                Message.occurred_at > since,
            )
            .order_by(Message.occurred_at, Message.id)
            .limit(20)
        ).all()
        if not replies:
            continue
        last = replies[-1]
        conversation = db.get(Conversation, chat.conversation_id)
        assert conversation is not None
        if not mailable(db, tenant_id, conversation, chat):
            chat.mailed_through = last.occurred_at  # dealt with, not sent
            continue
        who = names.shown(db, tenant_id, chat.conversation_id, [last.author_id])
        if send(
            db,
            tenant_id,
            "inbox.web_chat_reply",
            "email",
            chat.confirmed_address,
            {
                "reply": "\n\n".join(m.body or "" for m in replies),
                "from_name": who.get(last.author_id, ""),
            },
            f"web-chat-reply:{last.id}",
            "",
            None,
        ):
            chat.mailed_through = last.occurred_at
            sent += 1
    db.flush()
    return sent
