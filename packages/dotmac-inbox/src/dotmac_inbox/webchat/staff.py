"""What staff do with a website chat, as actions of the conversation, and what
is shown of it. What a visitor typed about themselves is said to be said."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import rating_road
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.records import Entry
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_inbox import (
    Status,
    silence,
)
from dotmac_inbox.models import ChatRating, Conversation, WebChat
from dotmac_inbox.screens import commands
from dotmac_inbox.webchat import names
from dotmac_inbox.webchat.answers import mailable
from dotmac_inbox.webchat.common import chat_off

REFUSED = {
    "full_name": T("inbox.refused.full_name", "Visitors aren't shown your full name."),
    "not_a_chat": T("inbox.refused.not_a_chat", "This is not a website chat."),
}
NAME_FIELD = ActionField(
    "display_name",
    T("inbox.web_chat.display_name", "Name visitors see"),
    "text",
    False,
    max_length=60,
)


def is_web_chat(record: Mapping[str, Any]) -> bool:
    return record.get("channel") == "webchat"


def _chat(ctx: ListContext, conversation_id: UUID) -> WebChat:
    commands.locked(ctx, conversation_id)
    chat = ctx.db.scalar(
        sa.select(WebChat)
        .where(
            WebChat.tenant_id == ctx.tenant_id,
            WebChat.conversation_id == conversation_id,
        )
        .with_for_update()
    )
    if chat is None:
        raise ActionRefused(REFUSED["not_a_chat"])
    return chat


def chat_name(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The person's own name for every chat, not only this one."""
    try:
        names.choose(
            ctx.db, ctx.tenant_id, ctx.actor.id, str(values.get("display_name") or "")
        )
    except names.NameRefused:
        raise ActionRefused(REFUSED["full_name"]) from None


def block(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    chat = _chat(ctx, record_id)
    chat.blocked_at = chat.blocked_at or ctx.now
    silence.settle(ctx.db, ctx.tenant_id, record_id, "blocked", ctx.now)
    ctx.db.flush()


def unblock(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _chat(ctx, record_id).blocked_at = None
    ctx.db.flush()


def _rating(ctx: ListContext, conversation_id: UUID, comment: str) -> str:
    """Shown to the person it is about, and to whoever administers the inbox."""
    found = ctx.db.scalar(
        sa.select(ChatRating).where(
            ChatRating.tenant_id == ctx.tenant_id,
            ChatRating.conversation_id == conversation_id,
        )
    )
    if found is None or not (
        ctx.can("inbox.administer") or str(found.person_id) == ctx.actor_id
    ):
        return ""
    top = rating_road.scale(ctx.db, ctx.tenant_id)
    return f"{found.score} of {max(top, found.score)}. {comment}".strip()


def chat_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    if not ctx.can("inbox.read") or offset:
        return []
    try:
        conversation_id = UUID(str(record_id))
    except ValueError:
        return []
    chat = ctx.db.scalar(
        sa.select(WebChat).where(
            WebChat.tenant_id == ctx.tenant_id,
            WebChat.conversation_id == conversation_id,
        )
    )
    if chat is None:
        return []
    conversation = ctx.db.get(Conversation, conversation_id)
    running = (
        conversation is not None
        and conversation.status != Status.RESOLVED.value
        and chat.blocked_at is None
    )
    unmailed = (
        conversation is not None
        and chat.confirmed_form == "email"
        and not mailable(ctx.db, ctx.tenant_id, conversation, chat)
    )
    facts = (
        (
            "off",
            "Web chat is off",
            "The visitor can't read this: web chat is off"
            if running and chat_off(ctx.db, ctx.tenant_id)
            else "",
        ),
        (
            "unmailed",
            "Not mailed",
            "Answers are not mailed: the linked customer doesn't have the "
            "confirmed address"
            if unmailed
            else "",
        ),
        ("name", "Name, said by visitor", chat.said_name),
        ("address", "Address, said by visitor", chat.said_address),
        (
            "confirmed",
            "Confirmed address",
            f"{chat.confirmed_address} (proves the mailbox, not the person; not "
            "enough to tell or change account matters)"
            if chat.confirmed_address
            else "",
        ),
        ("page", "Started on", chat.page),
        ("rating", "Rating", _rating(ctx, conversation_id, chat.rating_comment)),
        ("blocked", "Blocked", "Yes" if chat.blocked_at else ""),
    )
    return [
        Entry(
            id=f"{chat.id}:{code}",
            when=chat.created_at,
            who="",
            text=text,
            badge=label,
        )
        for code, label, text in facts
        if text
    ][:limit]
