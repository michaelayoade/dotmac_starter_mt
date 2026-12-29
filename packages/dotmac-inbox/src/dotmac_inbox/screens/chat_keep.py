"""Chats nobody was ever linked to go to the recycle bin after their days.
A linked one follows the inbox's own rule."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.keeping_times import removal_held
from dotmac_records import delete_record
from sqlalchemy.orm import Session

from dotmac_inbox.models import Conversation, WebChat
from dotmac_inbox.webchat import settings
from dotmac_inbox.webchat.bin import CHAT_RECORD_TYPE

logger = logging.getLogger(__name__)

_BATCH = 50


def remove_old(db: Session, tenant_id: UUID, now: datetime) -> int:
    if removal_held(db, tenant_id):  # a legal hold
        return 0
    days = int(settings.chosen(db, tenant_id, settings.KEEP_UNLINKED_DAYS))
    old = (
        sa.select(Conversation.last_message_at, Conversation.id)
        .join(
            WebChat,
            sa.and_(
                WebChat.tenant_id == Conversation.tenant_id,
                WebChat.conversation_id == Conversation.id,
            ),
        )
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.customer_id.is_(None),
            Conversation.deleted_at.is_(None),
            Conversation.last_message_at < now - timedelta(days=days),
        )
        .order_by(Conversation.last_message_at, Conversation.id)
        .limit(_BATCH)
    )
    removed = 0
    page = db.execute(old).all()
    while page:
        for _, conversation_id in page:
            # One that is held or refused stays and does not stop the others.
            try:
                with db.begin_nested():
                    delete_record(
                        db,
                        tenant_id=tenant_id,
                        code=CHAT_RECORD_TYPE,
                        record_id=conversation_id,
                        actor_id=None,  # by the keeping rule, not by a person
                        now=now,
                    )
                removed += 1
            except Exception:
                logger.exception("web chat not removed: %s", conversation_id)
            if removed >= _BATCH:
                return removed
        # past what stayed, so that refused chats never stand in front for ever
        last_at, last_id = page[-1]
        page = db.execute(
            old.where(
                sa.tuple_(Conversation.last_message_at, Conversation.id)
                > sa.tuple_(sa.literal(last_at), sa.literal(last_id))
            )
        ).all()
    return removed
