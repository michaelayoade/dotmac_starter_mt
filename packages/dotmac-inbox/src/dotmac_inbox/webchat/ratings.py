"""A visitor's rating of a chat, and the report over them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Party
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    Message,
    facts,
)
from dotmac_inbox.models import ChatRating, Conversation, WebChat
from dotmac_inbox.webchat import ports

#: Grouped lines carry their count of their own; the average is sum over count.
REPORT: Final = ReportDefinition(
    "inbox.chat_ratings",
    "Chat ratings per week, team and person",
    ReportShape(
        "inbox.chat_rating",
        group_by=("week", "team_name", "person_name"),
        totals=(Total("score"),),
        by_date="week",
    ),
)


def comments(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """What the visitor wrote, while the chat is there and not in the bin."""
    rows = db.execute(
        sa.select(ChatRating.id, WebChat.rating_comment)
        .join(
            WebChat,
            sa.and_(
                WebChat.tenant_id == ChatRating.tenant_id,
                WebChat.conversation_id == ChatRating.conversation_id,
            ),
        )
        .join(
            Conversation,
            sa.and_(
                Conversation.tenant_id == WebChat.tenant_id,
                Conversation.id == WebChat.conversation_id,
            ),
        )
        .where(
            ChatRating.tenant_id == scope.tenant_id,
            ChatRating.id.in_(ids),
            Conversation.deleted_at.is_(None),
        )
    )
    return {row[0]: row[1] for row in rows}


def give(
    db: Session,
    call: Any,
    conversation: Conversation,
    score: int,
) -> None:
    """Keep the rating with who answered last and the team, as they are now:
    a later hand-over moves no past rating. The week begins on Monday in the
    company's time."""
    person = db.scalar(
        sa.select(Message.author_id)
        .where(
            Message.tenant_id == call.tenant_id,
            Message.conversation_id == conversation.id,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(1)
    )
    name = person and db.scalar(
        sa.select(Party.display_name).where(
            Party.tenant_id == call.tenant_id, Party.id == person
        )
    )
    today = call.now.astimezone(company_zone(db, call.tenant_id)).date()
    db.add(
        ChatRating(
            tenant_id=call.tenant_id,
            conversation_id=conversation.id,
            score=score,
            week=today - timedelta(days=today.weekday()),
            person_id=person,
            person_name=str(name or "")[:200],
            team_name=ports.team_name(db, call.tenant_id, conversation.id)[:160],
        )
    )
    facts.rated(db, call.tenant_id, conversation.id, person, score, call.now)
    db.flush()


__all__ = ["REPORT", "comments", "give"]
