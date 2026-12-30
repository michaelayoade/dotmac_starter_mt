"""A warning to staff while the totals for all visitors are reached."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Status,
)
from dotmac_inbox.models import Conversation, WebChat
from dotmac_inbox.webchat import settings


def _lines(context: HealthContext) -> Sequence[HealthLine]:
    db, tenant_id = context.db, context.tenant_id
    if tenant_id is None:
        return []
    since = datetime.now(UTC) - timedelta(hours=1)
    lines = []
    for name, spec, column, mine in (
        (
            "Web chat: new chats in the last hour",
            settings.TOTAL_NEW_PER_HOUR,
            WebChat.created_at,
            (WebChat.tenant_id == tenant_id,),
        ),
        (
            "Web chat: codes sent in the last hour",
            settings.TOTAL_CODES_PER_HOUR,
            CommunicationDispatch.created_at,
            (
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.idempotency_key.like("web-chat-code:%"),
            ),
        ),
    ):
        count = db.scalar(sa.select(sa.func.count()).where(*mine, column > since)) or 0
        total = int(settings.chosen(db, tenant_id, spec))
        lines.append(
            HealthLine(
                name,
                f"{count} of {total}",
                NOT_WORKING if count >= total else WORKING,
            )
        )
    return lines


def open_chats(db: Session, tenant_id: UUID) -> tuple[LocalizedText, dict[str, int]]:
    """Said on the settings page, so that it is known before switching off."""
    count = db.scalar(
        sa.select(sa.func.count())
        .select_from(WebChat)
        .join(
            Conversation,
            sa.and_(
                Conversation.tenant_id == WebChat.tenant_id,
                Conversation.id == WebChat.conversation_id,
            ),
        )
        .where(
            WebChat.tenant_id == tenant_id,
            WebChat.blocked_at.is_(None),
            Conversation.status != Status.RESOLVED.value,
            Conversation.deleted_at.is_(None),
        )
    )
    return (
        LocalizedText(
            "inbox.settings.web_chat.open",
            "Website chats open now: {count}. Switched off, their visitors read "
            "nothing.",
        ),
        {"count": count or 0},
    )


HEALTH: Final = HealthSection(
    "inbox.web_chat",
    LocalizedText("inbox.health.web_chat", "Web chat limits"),
    _lines,
    alarm="now",
)

__all__ = ["HEALTH"]
