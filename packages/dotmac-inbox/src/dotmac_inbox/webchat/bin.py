"""Website chats in the shared recycle bin.

Only the conversation row is marked; its messages, read marks, waiting replies
and chat row follow it by row policy (``ib_0006``). Only web chats: the other
conversations have no delete. Never commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import list_file_links, release_file_link
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.recycle_bin import (
    ChildTable,
    DeletePreview,
    ExportRows,
    PersonQuery,
    PreviewLine,
    RecordHit,
    RecordTypeSpec,
    mark_deleted,
    marked_rows,
    restore_marked,
)
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Message,
)
from dotmac_inbox.models import (
    ChatRating,
    Conversation,
    ConversationReadState,
    LaterReply,
    MessageTransportRef,
    WebChat,
)
from dotmac_inbox.screens.record_files import PAGE_RECORD, RECORD_TYPE

CHAT_RECORD_TYPE = "inbox.web_chat"
#: Never exported.
_SECRET_COLUMNS = frozenset({"key_digest", "code_digest"})


def _row(item: Any) -> dict[str, object]:
    return {
        column.key: getattr(item, column.key)
        for column in item.__table__.columns
        if column.key not in _SECRET_COLUMNS
    }


def _of(db: Session, scope: TenantScope, model: Any, conversation_id: UUID) -> Any:
    return db.scalars(
        sa.select(model).where(
            model.tenant_id == scope.tenant_id,
            model.conversation_id == conversation_id,
        )
    ).all()


def _links(db: Session, scope: TenantScope, conversation_id: UUID) -> list[Any]:
    owners = [(PAGE_RECORD, conversation_id)]  # added on the page, never sent
    owners += [(RECORD_TYPE, m.id) for m in _of(db, scope, Message, conversation_id)]
    return [
        link
        for record_type, record_id in owners
        for link in list_file_links(
            db, scope=scope, record_type=record_type, record_id=record_id
        )
    ]


class WebChatHandler:
    """`dotmac_kernel.recycle_bin.RecordHandler` for website chats."""

    def find(
        self, db: Session, scope: TenantScope, query: PersonQuery
    ) -> Sequence[RecordHit]:
        matches: list[tuple[str, Any]] = []
        if query.email:
            email = query.email.strip().lower()
            matches.append(
                (
                    "email",
                    sa.or_(
                        WebChat.confirmed_address == email,
                        sa.func.lower(WebChat.said_address) == email,
                    ),
                )
            )
        if query.phone:
            phone = query.phone.strip()
            matches.append(
                (
                    "phone",
                    sa.or_(
                        WebChat.confirmed_address == phone,
                        WebChat.said_address == phone,
                    ),
                )
            )
        if query.name:
            name = query.name.strip().lower()
            matches.append(("name", sa.func.lower(WebChat.said_name) == name))
        hits: dict[UUID, RecordHit] = {}
        for matched, condition in matches:
            for chat in db.scalars(
                sa.select(WebChat).where(
                    WebChat.tenant_id == scope.tenant_id, condition
                )
            ):
                hits.setdefault(
                    chat.conversation_id,
                    RecordHit(chat.conversation_id, "Web chat", matched=matched),
                )
        return tuple(hits.values())

    def preview(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> DeletePreview:
        conversation = db.get(Conversation, record_id)
        chat = _of(db, scope, WebChat, record_id)
        sent = db.scalar(
            sa.select(sa.func.count())
            .select_from(MessageTransportRef)
            .join(
                Message,
                sa.and_(
                    Message.tenant_id == MessageTransportRef.tenant_id,
                    Message.id == MessageTransportRef.message_id,
                ),
            )
            .where(
                Message.tenant_id == scope.tenant_id,
                Message.conversation_id == record_id,
            )
        )
        refused = None
        if conversation is None or not chat or sent:
            refused = "Only a website chat can be deleted."
        return DeletePreview(
            goes=(
                PreviewLine("Messages", len(_of(db, scope, Message, record_id))),
                PreviewLine("Files", len(_links(db, scope, record_id))),
            ),
            stays=(),
            refused=refused,
        )

    def export(self, db: Session, scope: TenantScope, record_id: UUID) -> ExportRows:
        conversation = db.get(Conversation, record_id)
        return {
            "conversation": []
            if conversation is None or conversation.tenant_id != scope.tenant_id
            else [_row(conversation)],
            **{
                name: [_row(one) for one in _of(db, scope, model, record_id)]
                for name, model in (
                    ("chat", WebChat),
                    ("messages", Message),
                    ("later_replies", LaterReply),
                    ("read_marks", ConversationReadState),
                )
            },
        }

    def delete(
        self,
        db: Session,
        scope: TenantScope,
        record_id: UUID,
        entry_id: UUID,
        now: datetime,
    ) -> None:
        mark_deleted(
            db,
            scope,
            Conversation,
            Conversation.id == record_id,
            entry_id=entry_id,
            now=now,
        )

    def restore(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        restore_marked(db, scope, entry_id, Conversation)

    def parts(self, db: Session, scope: TenantScope, record_id: UUID) -> Sequence[UUID]:
        return [link.file_id for link in _links(db, scope, record_id)]

    def remove(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        """Let go of the files before the rows are deleted, and of the link from
        the rating's figures, which stay."""
        for row in db.scalars(marked_rows(scope, Conversation, entry_id)).all():
            for rating in _of(db, scope, ChatRating, row.id):
                rating.conversation_id = None
            for link in _links(db, scope, row.id):
                release_file_link(
                    db,
                    scope=scope,
                    file_id=link.file_id,
                    record_type=link.record_type,
                    record_id=link.record_id,
                )


WEB_CHAT = WebChatHandler()


def web_chat_record_type() -> RecordTypeSpec:
    models = "dotmac_inbox.models"
    return RecordTypeSpec(
        CHAT_RECORD_TYPE,
        "Web chat",
        "dotmac_inbox.webchat.bin:WEB_CHAT",
        (f"{models}:Conversation",),
        children=(
            ChildTable(f"{models}:ConversationReadState", "conversation_id"),
            ChildTable(f"{models}:LaterReply", "conversation_id"),
            ChildTable(f"{models}:WebChat", "conversation_id"),
            ChildTable("dotmac_inbox:Message", "conversation_id"),
        ),
    )
