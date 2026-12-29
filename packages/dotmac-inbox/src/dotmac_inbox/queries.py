"""What other modules ask of inbox's conversations, as named columns: nothing
comes back as a table row, so nothing is written or locked through it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, Message, answers_them


def conversations_seen(tenant_id: UUID) -> sa.Select[Any]:
    """Every conversation of the company, finished ones too: tenant_id, id,
    channel, status, muted, subject. Asks no right: the caller asks it, and
    gives nothing of it to a page without. Never the source of a list, export or
    API."""
    return sa.select(
        Conversation.tenant_id,
        Conversation.id,
        Conversation.channel,
        Conversation.status,
        Conversation.muted,
        Conversation.subject,
    ).where(Conversation.tenant_id == tenant_id)


def last_said(tenant_id: UUID) -> Any:
    """Each conversation's messages, newest first (``place`` 1); a note to
    ourselves is not one. A subquery: conversation_id, id, direction,
    occurred_at, place. Asks no right: the caller asks it, and gives nothing of
    it to a page without."""
    return (
        sa.select(
            Message.conversation_id,
            Message.id,
            Message.direction,
            Message.occurred_at,
            sa.func.row_number()
            .over(
                partition_by=Message.conversation_id,
                order_by=(Message.occurred_at.desc(), Message.id.desc()),
            )
            .label("place"),
        )
        .where(
            Message.tenant_id == tenant_id,
            Message.direction != Direction.INTERNAL.value,
            answers_them(),
        )
        .subquery()
    )
