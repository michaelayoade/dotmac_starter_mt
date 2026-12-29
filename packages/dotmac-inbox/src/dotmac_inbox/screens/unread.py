"""What each person has not read: a customer's message newer than the last time
they opened the conversation, or one they marked as unread."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Message,
)
from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, ConversationReadState
from dotmac_inbox.screens import commands
from dotmac_inbox.service import mark_conversation_read

#: The cursor of one marked as unread: before every message.
_HELD = datetime(1970, 1, 1, tzinfo=UTC)
#: The press comes back to the record's page, which must not read it again.
_HELD_FOR = timedelta(minutes=1)


def _unread(tenant_id: UUID, person_id: UUID) -> Any:
    """A select of the ids of the conversations this person has not read."""
    mine = sa.and_(
        ConversationReadState.tenant_id == Conversation.tenant_id,
        ConversationReadState.conversation_id == Conversation.id,
        ConversationReadState.actor_id == person_id,
    )
    newer = sa.exists().where(
        Message.tenant_id == Conversation.tenant_id,
        Message.conversation_id == Conversation.id,
        Message.direction == Direction.INBOUND.value,
        sa.or_(
            ConversationReadState.id.is_(None),
            Message.created_at > ConversationReadState.last_read_at,
        ),
    )
    return (
        sa.select(Conversation.id)
        .outerjoin(ConversationReadState, mine)
        .where(
            Conversation.tenant_id == tenant_id,
            sa.or_(newer, ConversationReadState.last_read_at == _HELD),
        )
    )


def column(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, bool]:
    found = set(
        db.scalars(
            _unread(scope.tenant_id, viewer.person_id).where(
                Conversation.id.in_(list(ids))
            )
        )
    )
    return {one: one in found for one in ids}


def of_mine(scope: TenantScope, value: str, person_id: UUID) -> Any:
    if value != "yes":
        raise ValueError(value)
    return _unread(scope.tenant_id, person_id)


def _state(ctx: ListContext, record_id: UUID) -> ConversationReadState | None:
    return ctx.db.scalar(
        sa.select(ConversationReadState).where(
            ConversationReadState.tenant_id == ctx.tenant_id,
            ConversationReadState.conversation_id == record_id,
            ConversationReadState.actor_id == ctx.actor.id,
        )
    )


def opened(ctx: ListContext, record_id: UUID) -> None:
    """The person has the conversation in front of them: read, for them."""
    state = _state(ctx, record_id)
    if state is not None and state.last_read_at.replace(tzinfo=UTC) == _HELD:
        marked = state.updated_at
        if ctx.now - marked.replace(tzinfo=marked.tzinfo or UTC) < _HELD_FOR:
            return
    try:
        # two tabs at once: the other one has made the mark
        with conflict_savepoint(ctx.db):
            mark_conversation_read(
                ctx.db,
                tenant_id=ctx.tenant_id,
                conversation_id=record_id,
                actor_id=ctx.actor.id,
                through_message_id=None,
                read_at=ctx.now,
            )
    except IntegrityError:
        return


def mark_unread(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """For this person only; nothing about the conversation changes."""
    commands.locked(ctx, record_id)
    state = _state(ctx, record_id)
    if state is None:
        state = ConversationReadState(
            tenant_id=ctx.tenant_id,
            conversation_id=record_id,
            actor_id=ctx.actor.id,
            last_read_at=_HELD,
        )
        ctx.db.add(state)
    state.last_read_message_id, state.last_read_at = None, _HELD
    ctx.db.flush()


__all__ = ["column", "mark_unread", "of_mine", "opened"]
