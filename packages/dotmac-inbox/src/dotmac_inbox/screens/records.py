"""The messages beside a conversation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import list_file_links
from dotmac_kernel import hold_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry, EntryLink
from sqlalchemy.orm import Session

from dotmac_inbox import Direction, Message
from dotmac_inbox.models import MessageAttachment
from dotmac_inbox.screens import commands
from dotmac_inbox.screens.record_files import PAGE_RECORD, RECORD_TYPE

_BADGE = {
    Direction.INBOUND.value: "Received",
    Direction.OUTBOUND.value: "Reply",
    Direction.INTERNAL.value: "Internal note",
}


def message_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Replies and internal notes, newest first; staff's page only."""
    if not ctx.can("inbox.read"):
        return []
    try:
        conversation_id = UUID(str(record_id))
    except ValueError:
        return []
    rows = ctx.db.scalars(
        sa.select(Message)
        .where(
            Message.tenant_id == ctx.tenant_id,
            Message.conversation_id == conversation_id,
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = rows.all()
    failed = {
        message.id
        for message, _ in commands.failed_replies(
            ctx.db, ctx.tenant_id, conversation_id
        )
    }
    return [
        Entry(
            id=str(m.id),
            when=m.occurred_at,
            who="",
            text=m.body or "",
            badge="Not sent"
            if m.id in failed
            else _BADGE.get(m.direction, m.direction),
        )
        for m in rows
    ]


def file_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """The files of the conversation's messages, newest first, by our name."""
    if not ctx.can("inbox.read"):
        return []
    try:
        conversation_id = UUID(str(record_id))
    except ValueError:
        return []
    messages = ctx.db.execute(
        sa.select(Message.id, Message.direction)
        .where(
            Message.tenant_id == ctx.tenant_id,
            Message.conversation_id == conversation_id,
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(200)
    ).all()
    ids = [row.id for row in messages]
    said_how = {
        Direction.INBOUND.value: "",
        Direction.OUTBOUND.value: "Sent",
        Direction.INTERNAL.value: "Internal note",
    }
    owners = [(PAGE_RECORD, conversation_id, "Not sent")]
    owners += [(RECORD_TYPE, row.id, said_how[row.direction]) for row in messages]
    scope = TenantScope(ctx.tenant_id)
    found = [
        (one, how)
        for record_type, owner_id, how in owners
        for one in list_file_links(
            ctx.db, scope=scope, record_type=record_type, record_id=owner_id
        )
    ]
    missing = ctx.db.scalars(
        sa.select(MessageAttachment)
        .where(
            MessageAttachment.tenant_id == ctx.tenant_id,
            MessageAttachment.message_id.in_(ids),
            MessageAttachment.status != "kept",
        )
        .order_by(MessageAttachment.created_at.desc())
    ).all()
    said = [
        Entry(
            id=str(one.id),
            when=one.created_at,
            who="",
            text="Attachment on its way"
            if one.status == "waiting"
            else "Attachment not fetched",
            badge=one.code,
        )
        for one in (missing if offset == 0 else ())
    ]
    return said + [
        Entry(
            id=str(one.link_id),
            when=one.linked_at,
            who="",
            text=one.original_filename,
            badge=how,
            link=EntryLink(
                route="files:staff:download",
                params={
                    "record_type": one.record_type,
                    "record_id": str(one.record_id),
                    "file_id": str(one.file_id),
                },
                read="inbox.read",
            ),
        )
        for one, how in found[offset : offset + limit]
    ]


def reminder_waits(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, bool]:
    """Whether a reminder about the conversation waits for somebody to take it."""
    refs = [str(one) for one in ids]
    found = hold_road.waiting(db, scope.tenant_id, "conversation", refs)
    return {one: True for one in ids if str(one) in found}


def reminder_waits_on(row: Mapping[str, Any]) -> bool:
    return str(row.get("reminder_waits")).lower() in ("true", "yes")
