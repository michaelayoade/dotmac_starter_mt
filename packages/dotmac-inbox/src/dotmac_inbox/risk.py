"""A customer who gave a low rating, for ``customers.risk_facts``. What they
wrote is not passed on."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inbox.models import ChatRating, Conversation


class LowRating:
    label = "Gave a low rating"
    right = "inbox.read"
    numbers = ("rating_at_most", "rating_days")

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        at_most, days = numbers[0], max(numbers[1], 1)
        rows = db.execute(
            select(Conversation.customer_id, ChatRating.score, ChatRating.week)
            .join(
                ChatRating,
                (ChatRating.tenant_id == Conversation.tenant_id)
                & (ChatRating.conversation_id == Conversation.id),
            )
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.customer_id.is_not(None),
                ChatRating.score <= at_most,
                ChatRating.week
                >= company_day(db, tenant_id, now - timedelta(days=days)),
            )
            .order_by(ChatRating.week)
        )
        return {
            customer: (f"Rated {score} in the week of {week:%d %b %Y}", week)
            for customer, score, week in rows
        }


LOW_RATING = LowRating()

__all__ = ["LOW_RATING", "LowRating"]
